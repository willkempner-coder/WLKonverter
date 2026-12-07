import array
import collections
import csv
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import xml.etree.ElementTree as ET

if sys.platform == 'emscripten':
    import browser_audio
else:
    import concurrent.futures
    import ctypes
    import subprocess
    browser_audio = None

TICKS=254016000000
RATE=800
BIN_DAY=re.compile(r'\b(?:shoot[ _-]*)?day[ _-]*0*(\d+)\b',re.I)
WAV_SUFFIXES={'.wav','.bwf','.aif','.aiff','.flac'}
HEADER=['Video ID','Video clip','Audio ID','Production audio','Video start in audio (sec)','Match','Scene','Take name','Include']
FORMAT=1

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def read_project(path):
    with gzip.open(path,'rb') as stream:
        root=ET.parse(stream).getroot()
    project=root.find("Project[@ObjectID='1']")
    if project is None or project.get('Version')!='45':
        raise ValueError('This beta supports the Premiere project format used by Premiere 2026 on ANGLERS. Save a fresh .prproj in that version.')
    return root

def get_index(root):
    return {key:n for n in root if (key:=n.get('ObjectID') or n.get('ObjectUID'))}

def resolve(index,node):
    if node is None:return None
    return index.get(node.get('ObjectRef') or node.get('ObjectURef'))

def inventory(root, index, project, video_bin, audio_bin):
    clips=[]
    def online(path):
        return browser_audio.hasMedia(str(path)) if browser_audio else path.is_file()
    def visit(node, bins):
        if node is None:return
        if node.tag in ('RootProjectItem','BinProjectItem'):
            if node.tag=='BinProjectItem':bins=(*bins,node.findtext('ProjectItem/Name',''))
            for child in node.findall('ProjectItemContainer/Items/Item'):
                visit(resolve(index,child),bins)
            return
        master=resolve(index,node.find('MasterClip'))
        if master is None:return
        members=[resolve(index,ref) for ref in master.findall('Clips/Clip')]
        for kind,selection in (('Video',video_bin),('Audio',audio_bin)):
            if selection and (selection.casefold() not in [s.casefold() for s in bins]
                              and selection.casefold()!='/'.join(bins).casefold()):continue
            if kind=='Audio' and any(x is not None and x.tag=='VideoClip' for x in members):continue
            for primitive in members:
                if primitive is None or primitive.tag!=kind+'Clip':continue
                source=resolve(index,primitive.find('Clip/Source'))
                media=resolve(index,source.find('.//Media')) if source is not None else None
                if media is None:continue
                stream=resolve(index,media.find(kind+'Stream'))
                if stream is None or stream.findtext('IsStill')=='true':continue
                name=node.findtext('ProjectItem/Name') or media.findtext('Title','Source')
                relative=media.findtext('RelativePath','')
                chosen=[Path(media.findtext(k,'')) for k in ('ActualMediaFilePath','FilePath') if media.findtext(k)]
                if relative:chosen.append(project.parent/relative)
                if not chosen:continue
                path=next((p.resolve() for p in chosen if online(p)),chosen[0])
                if kind=='Audio' and path.suffix.lower() not in WAV_SUFFIXES:continue
                duration=int(stream.findtext('Duration','0'))
                if duration<=0:continue
                d=last_day(bins,path)
                clips.append(dict(id=node.get('ObjectUID'),master=master.get('ObjectUID'),path=str(path),
                    display=name, bin='/'.join(bins), start=int(media.findtext('Start','0'))/TICKS,
                    duration=duration/TICKS, day=d, video=kind=='Video', online=online(path)))
                break
    visit(root.find('RootProjectItem'),())
    unique={}
    for item in clips:
        unique.setdefault((item['video'],item['path']),item)
    return list(unique.values())

def last_day(bins,path):
    for part in reversed([*path.parent.parts,*bins]):
        if m:=BIN_DAY.search(part):return int(m[1])
    return 0

def slate(audio):
    name=Path(audio['path']).stem
    # Require both a numeral and a distinct take marker to infer a scene.
    m=re.fullmatch(r'(?:(?:SC|SCENE)[ _-]*)?\+?(\d+)[ _-]*([A-Za-z0-9 ]*?)[ _-]*T(?:AKE)?[ _-]*(\d+)(?:[ _-]+FALSE)?',name,re.I)
    if not m:return '', ''
    scene=str(int(m[1])); shot=re.sub(r'\s+','',m[2])
    return scene,f'{scene}{shot}_{int(m[3])}'

def same_day(v,a):
    return not v['day'] or not a['day'] or v['day']==a['day']

def overlap(v,a):
    return max(0,min(v['start']+v['duration'],a['start']+a['duration'])-max(v['start'],a['start']))

def extract(ffmpeg,clip):
    seek=['-ss',str(clip['probe_start']),'-t',str(clip['probe_duration'])] if 'probe_start' in clip else []
    if browser_audio:
        result=browser_audio.extract(clip['path'], *seek)
        return array.array('f', result.to_py().tobytes())
    try:
        raw=subprocess.check_output([ffmpeg,'-nostdin','-v','error','-threads','1',*seek,'-i',clip['path'],
            '-map','0:a:0','-af','pan=mono|c0=c0,highpass=f=100','-ar',str(RATE),'-f','f32le','-'],
            stderr=subprocess.DEVNULL,timeout=180)
        return array.array('f',raw)
    except (OSError,subprocess.SubprocessError):
        return array.array('f')

def waveform(ffmpeg,videos,audio,exclude=None,label="camera scratch audio"):
    if browser_audio:
        return browser_waveform(videos,audio,exclude,label)
    lib=ctypes.CDLL(str(Path(__file__).with_name('correlation.dylib')))
    prepare=lib.prepare_recording
    prepare.argtypes=[ctypes.POINTER(ctypes.c_float),ctypes.c_size_t,ctypes.c_size_t]
    prepare.restype=ctypes.c_void_p
    match=lib.match_prepared
    match.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_float),ctypes.c_size_t,ctypes.POINTER(ctypes.c_size_t)]
    match.restype=ctypes.c_double
    release=lib.release_recording
    release.argtypes=[ctypes.c_void_p]
    release.restype=None
    def pointer(x):
        return (ctypes.c_float*len(x)).from_buffer(x)
    result={}
    if not videos:return result
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        # Keep one recorder roll in memory at a time. Three deterministic probes per shot.
        probes={}
        for i,(video,values) in enumerate(zip(videos,pool.map(lambda clip:extract(ffmpeg,clip),videos)),1):
            if i==1 or i%10==0 or i==len(videos):
                print(f'Reading {label}: {i} of {len(videos)} clips.',flush=True)
            k=min(len(values)//3,RATE*5)
            if k<RATE//2:continue
            offsets=sorted({k//2,(len(values)-k)//2,max(0,len(values)-k-k//2)})
            probes[video['id']]=[(i,values[i:i+k]) for i in offsets]
        for i,a in enumerate(audio,1):
            eligible=[v for v in videos if v['id'] in probes and same_day(v,a) and (not exclude or a['id'] not in exclude.get(v['id'],set()))]
            if not eligible:continue
            print(f'Comparing recorder file {i} of {len(audio)}: {a["display"]}',flush=True)
            samples=extract(ffmpeg,a)
            if not samples:continue
            audio_pointer=pointer(samples)
            cached=prepare(audio_pointer,len(samples),max(len(p) for v in eligible for _,p in probes[v['id']]))
            if not cached:raise ValueError('Could not allocate waveform comparison buffers.')
            def compare(v):
                if not same_day(v,a) or (exclude and a['id'] in exclude.get(v['id'],set())):return None
                scores=[]
                for index,probe in probes.get(v['id'],[]):
                    offset=ctypes.c_size_t()
                    score=match(cached,pointer(probe),len(probe),ctypes.byref(offset))
                    delta=(offset.value-index)/RATE
                    if -v['duration']<delta<a['duration']:scores.append((score,delta))
                if not scores:return None
                peak=max(scores)
                agree=sorted((s for s in scores if abs(s[1]-peak[1])<.07),reverse=True)
                return ((sum(s[0] for s in agree[:2])/len(agree[:2])) if len(agree)>1 else peak[0]*.8, peak[1], a)
            futures=[pool.submit(compare,v) for v in eligible]
            try:
                for j,(v,future) in enumerate(zip(eligible,futures),1):
                    m=future.result()
                    if m:result.setdefault(v['id'],[]).append(m)
                    if j%5==0 or j==len(eligible):
                        print(f'Recorder file {i} of {len(audio)}: compared {j} of {len(eligible)} clips.',flush=True)
            finally:
                concurrent.futures.wait(futures)
                release(cached)
    return {vid:sorted(c,key=lambda x:x[0],reverse=True) for vid,c in result.items()}

def browser_waveform(videos,audio,exclude,label):
    probes={}
    for i,v in enumerate(videos,1):
        print(f'Reading {label}: {i} of {len(videos)} clips.',flush=True)
        values=extract(None,v)
        k=min(len(values)//3,RATE*5)
        if k<RATE//2:continue
        offsets=sorted({k//2,(len(values)-k)//2,max(0,len(values)-k-k//2)})
        probes[v['id']]=[(offset,values[offset:offset+k]) for offset in offsets]
    results=collections.defaultdict(list)
    for i,a in enumerate(audio,1):
        eligible=[v for v in videos if v['id'] in probes and same_day(v,a)
                  and (not exclude or a['id'] not in exclude.get(v['id'],set()))]
        if not eligible:continue
        print(f'Comparing recorder file {i} of {len(audio)}: {a["display"]}',flush=True)
        samples=extract(None,a)
        if not samples:continue
        longest=max(len(probe) for v in eligible for _,probe in probes[v['id']])
        recording=browser_audio.prepareRecording(samples.tobytes(),longest)
        for v in eligible:
            scores=[]
            for offset,probe in probes[v['id']]:
                score,index=browser_audio.matchRecording(recording,probe.tobytes()).to_py()
                delta=(index-offset)/RATE
                if -v['duration']<delta<a['duration']:scores.append((score,delta))
            if not scores:continue
            peak=max(scores)
            agree=sorted((s for s in scores if abs(s[1]-peak[1])<.07),reverse=True)
            confidence=sum(s[0] for s in agree[:2])/2 if len(agree)>1 else peak[0]*.8
            results[v['id']].append((confidence,peak[1],a))
        del recording
    return {vid:sorted(matches,key=lambda match:match[0],reverse=True) for vid,matches in results.items()}

def detect_copies(ffmpeg,videos):
    if not ffmpeg:return set()
    by_path={v['path']:v for v in videos}
    pairs=[]
    for v in videos:
        path=Path(v['path'])
        stem=re.sub(r'_\d+$','',path.stem)
        if stem==path.stem:continue
        other=by_path.get(str(path.with_name(stem+path.suffix)))
        if other and v['online'] and other['online'] and v['start']==other['start'] and v['duration']==other['duration']:
            pairs.append((other,v))
    def same(pair):
        original,copy=pair
        def sample(clip,offset):
            if browser_audio:
                return browser_audio.samplePicture(clip['path'],offset).to_py().tobytes()
            return subprocess.check_output([ffmpeg,'-nostdin','-v','error','-threads','1','-ss',str(offset),
                '-i',clip['path'],'-map','0:v:0','-frames:v','2','-an','-c:v','rawvideo','-threads','1',
                '-f','hash','-hash','sha256','-'],stderr=subprocess.DEVNULL,timeout=25)
        try:
            for pos in (0,.33,.67,.95):
                a=sample(original,original['duration']*pos)
                b=sample(copy,copy['duration']*pos)
                if not a or a!=b or b'e3b0c44298fc1c149afbf4c8996fb924' in a:return None
            return copy['id']
        except (OSError, subprocess.SubprocessError if not browser_audio else RuntimeError):return None
    if pairs: print(f'Comparing decoded frames for {len(pairs)} possible duplicate pairs.',flush=True)
    if browser_audio: return set(filter(None,map(same,pairs)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        return set(filter(None,pool.map(same,pairs)))

def csv_text(rows):
    stream=io.StringIO()
    csv.writer(stream,delimiter='\t',lineterminator='\n').writerows(rows)
    return stream.getvalue()

def analyze(project,folder,video_bin,audio_bin,ffmpeg,mode,multi=False):
    root=read_project(project)
    items=inventory(root,get_index(root),project,video_bin,audio_bin)
    videos=sorted((x for x in items if x['video']),key=lambda x:(x['day'],not x['start'],x['start'],x['path']))
    audio=[x for x in items if not x['video']]
    print(f'Found {len(videos)} camera clips and {len(audio)} production audio files.',flush=True)
    if not videos:raise ValueError('No camera clips found. Check the camera bin name or clear it to scan all bins.')
    if not audio:print('No production audio found in the selected bin. The review will include camera-only clips.',flush=True)
    if browser_audio and ffmpeg:
        missing=sum(not clip['online'] for clip in items)
        if items and missing==len(items):
            raise ValueError('No linked media matched the selected folder. Choose the common parent folder or use timecode only.')
        browser_audio.reportMissing(missing)
    ids={x['id']:f'V{i:03d}' for i,x in enumerate(videos,1)}
    ids.update({x['id']:f'A{i:03d}' for i,x in enumerate(audio,1)})
    decisions={}
    notes={}
    unresolved=[]
    online_audio=[a for a in audio if a['online']]
    for v in videos:
        key=v['id']
        candidates=[a for a in audio if same_day(v,a) and v['start'] and a['start']
            and overlap(v,a)>=max(.12,.6*min(v['duration'],a['duration']))]
        decisions[key]=[]
        notes[key]='Unmatched'
        if mode!='waveform' and (len(candidates)==1 or (multi and candidates)):
            decisions[key]=[(a,v['start']-a['start'],'Timecode') for a in candidates]
        else:
            unresolved.append(v)
            if candidates:notes[key]='Review: multiple timecode matches'
    if ffmpeg and mode!='timecode':
        targets=videos if multi else unresolved
        if targets:
            print(f'Comparing scratch audio for {len(targets)} clips. Long recorder rolls can take a while.',flush=True)
        excludes={key:{a['id'] for a,_,_ in matches} for key,matches in decisions.items()}
        result=waveform(ffmpeg,[v for v in targets if v['online']],online_audio,excludes)
        for key,matches in result.items():
            score,offset,a=matches[0]
            primary=score>=.32 and (multi or len(matches)==1 or score-matches[1][0]>=.09)
            accepted=[(a,offset,f'Waveform {score:.2f}')] if primary else []
            if multi:
                accepted.extend((other,delta,f'Waveform {confidence:.2f}') for confidence,delta,other in matches[1:] if confidence>=.46)
            if accepted:decisions[key].extend(accepted)
            elif not decisions[key] and score>=.18:
                notes[key]=f'Review: {ids[a["id"]]} at {offset:.3f}s ({score:.2f})'
        if multi and len(online_audio)>1:
            anchors=[]
            offsets={}
            excludes={}
            for v in videos:
                key=v['id']
                anchor=next(((a,d) for a,d,_ in decisions[key] if a['online']),None)
                if not anchor:continue
                a,offset=anchor
                start=max(0,offset)
                length=min(v['duration']-(start-offset),a['duration']-start)
                if length<1.5:continue
                excludes[key]={source['id'] for source,_,_ in decisions[key]}
                if all(x['id'] in excludes[key] or not same_day(v,x) for x in online_audio):continue
                offsets[key]=offset-start
                anchors.append(dict(v,path=a['path'],duration=length,probe_start=start,probe_duration=length))
            if anchors:
                print('Checking for additional lavs against already synced production audio.',flush=True)
                result=waveform(ffmpeg,anchors,online_audio,excludes,"synced production audio")
                for key,matches in result.items():
                    for score,delta,a in matches:
                        if score>=.42:decisions[key].append((a,delta+offsets[key],f'Lav waveform {score:.2f}'))
    duplicate_ids=detect_copies(ffmpeg,videos)
    rows=[]
    matched=0
    assigned=0
    for v in videos:
        matches=decisions[v['id']]
        duplicate=v['id'] in duplicate_ids
        matched+=bool(matches) and not duplicate
        assigned+=len(matches) if not duplicate else 0
        scene,name=next(((scene,name) for audio,_,_ in matches if (sl:=slate(audio))[0] for scene,name in [sl]),('',''))
        rows.append([ids[v['id']],v['display'],'; '.join(ids[a['id']] for a,_,_ in matches),
                     '; '.join(a['display'] for a,_,_ in matches),'; '.join(f'{d:.6f}' for _,d,_ in matches),
                     'Duplicate picture sample' if duplicate else '; '.join(label for _,_,label in matches) or notes[v['id']],
                     scene,name or Path(v['path']).stem,'no' if duplicate else 'yes'])
    folder.joinpath('review.tsv').write_text(csv_text([HEADER,*rows]))
    catalog=[['Audio ID','Production file','Bin','Path']]+[[ids[a['id']],a['display'],a['bin'],a['path']] for a in audio]
    folder.joinpath('audio.tsv').write_text(csv_text(catalog))
    folder.joinpath('catalog.json').write_text(json.dumps({'format':FORMAT,'digest':digest(project),
        'project':str(project),'media':{ids[x['id']]:x for x in items}}))
    print(f'{matched} matched clips, {assigned} audio placements. {len(videos)-matched-len(duplicate_ids)} camera-only or unresolved. {len(duplicate_ids)} duplicate exclusions.',flush=True)

def build_plan(root,index,folder):
    import math
    folder=Path(folder)
    catalog=json.loads(folder.joinpath('catalog.json').read_text())
    if catalog['format']!=FORMAT or catalog['digest']!=digest(sys.argv[1]):
        raise ValueError('The Premiere project changed after analysis. Analyze the saved version again.')
    scene_mode="scenes" in sys.argv[4:]
    group_angles="angles" in sys.argv[4:]
    media=catalog['media']
    rows=list(csv.DictReader(io.StringIO(folder.joinpath('review.tsv').read_text()),delimiter='\t'))
    if not rows or set(rows[0])!=set(HEADER):raise ValueError('The review table is missing required columns.')
    seen=set();names=collections.Counter();entries=[];matched=collections.defaultdict(list)
    for row in rows:
        if row['Include'].strip().casefold() in {'no','0','false'}:continue
        vid=row['Video ID'].strip()
        if vid not in media or not media[vid]['video'] or vid in seen:
            raise ValueError(f'Invalid or repeated camera ID: {vid}.')
        seen.add(vid);v=media[vid]
        audio_ids=[x.strip() for x in row['Audio ID'].split(';')] if row['Audio ID'].strip() else []
        offset_text=[x.strip() for x in row['Video start in audio (sec)'].split(';')] if audio_ids else []
        if len(audio_ids)!=len(offset_text) or len(set(audio_ids))!=len(audio_ids):
            raise ValueError(f'{vid}: enter one offset per unique Audio ID. Separate multiple values with semicolons.')
        sources=[]
        aid=audio_ids[0] if audio_ids else None
        position=round(v['start']*TICKS)
        for key,value in zip(audio_ids,offset_text):
            a=media.get(key)
            if a is None or a['video']:raise ValueError(f'{vid} has an invalid production audio ID: {key}.')
            offset=float(value)
            if not math.isfinite(offset) or not -v['duration']<offset<a['duration']:
                raise ValueError(f'{vid}: the entered offset does not overlap {key}.')
            if key==aid:position=round((a['start']+offset)*TICKS)
            sources.append((a,position-round(offset*TICKS)))
        manual=row['Include'].strip().casefold()=='angle'
        if (group_angles or manual) and sources:
            duration_ticks=round(v['duration']*TICKS)
            best=None
            for a,anchor in sources:
                for earlier in reversed(matched[a['id']]):
                    old_anchor=next(t for old,t in earlier['audio'] if old['id']==a['id'])
                    shifted=position+old_anchor-anchor
                    previous=earlier['v'][0][1]
                    previous_duration=round(earlier['primary']['duration']*TICKS)
                    common=min(previous+previous_duration,shifted+duration_ticks)-max(previous,shifted)
                    shorter=min(previous_duration,duration_ticks)
                    if common>=.8*shorter and shorter>0 and (best is None or common>best[0]):
                        best=(common,earlier,shifted,old_anchor-anchor)
            if best:
                _,earlier,shifted,delta=best
                earlier['v'].append((v,shifted))
                existing={a['id'] for a,_ in earlier['audio']}
                for a,t in sources:
                    if a['id'] not in existing:
                        earlier['audio'].append((a,t+delta))
                        matched[a['id']].append(earlier)
                continue
            if manual:raise ValueError(f'{vid}: an angle needs an earlier clip that overlaps on a shared recording.')
        name=row['Take name'].strip() or Path(v['path']).stem
        names[name]+=1
        unique_name=name if names[name]==1 else f'{name} ({names[name]})'
        entry=dict(v=[(v,position)],audio=sources,primary=v,name=unique_name,
                   scene=row['Scene'].strip() if scene_mode else '')
        entries.append(entry)
        for a,_ in sources:matched[a["id"]].append(entry)
    if not entries:raise ValueError('Include at least one camera clip.')
    return entries

if __name__=='__main__':
    project,folder,video_bin,audio_bin,ffmpeg,mode,*options=sys.argv[1:]
    analyze(Path(project).resolve(),Path(folder),video_bin.strip(),audio_bin.strip(),ffmpeg,mode,"multi" in options)
