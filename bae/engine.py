import collections,copy,gzip,json,os,pathlib,re,uuid,xml.etree.ElementTree as E
def read_project(path):
 with gzip.open(path,'rb') as f:
  return E.parse(f).getroot()
def ix(root):
 return {key:n for n in root if (key:=n.get('ObjectID') or n.get('ObjectUID'))}
import sys
args=sys.argv
o=read_project(args[1])
r=E.parse(pathlib.Path(__file__).with_name('template.xml')).getroot()
ri,oi=ix(r),ix(o)
T=254016000000
F=10594584000
S=5292000
uid=lambda:str(uuid.uuid4())
counter=max(int(k) for k in oi if k.isdecimal())
def add(node):
 global counter
 if 'ObjectID' in node.attrib:
  counter+=1
  node.set('ObjectID',str(counter))
  attr='ObjectRef'; key=str(counter)
 else:
  key=uid()
  node.set('ObjectUID',key)
  attr='ObjectURef'
 for child in node.iter():
  if child.tag in ('ID','ClipID','DefMappingID') and child.text and re.fullmatch('[0-9a-f-]{36}',child.text):child.text=uid()
 o.append(node); oi[key]=node
 return {attr:key}
def deref(ref, db=oi):
 return db[ref.get('ObjectRef') or ref.get('ObjectURef')]
def ref(node):
 return {'ObjectRef':node.get('ObjectID')} if node.get('ObjectID') else {'ObjectURef':node.get('ObjectUID')}
def setv(node,path,value):
 target=node.find(path)
 if target is None:
  prefix,_,tag=path.rpartition('/')
  target=E.SubElement(node.find(prefix) if prefix else node,tag)
 target.text=str(value)
def refs(node,tag,values):
 for c in list(node):node.remove(c)
 for i,x in enumerate(values):E.SubElement(node,tag,Index=str(i),**x)
def clone_family(seeds, stop=()):
 memo={}
 def clone(key):
  if key in memo:return memo[key]
  old=ri[key]; new=copy.deepcopy(old); mapping=add(new);memo[key]=mapping
  for child in new.iter():
   for attr in ('ObjectRef','ObjectURef'):
    x=child.get(attr)
    if x and x not in stop: child.attrib.update(clone(x))
  return mapping
 for s in seeds:clone(s)
 return lambda k:deref(memo[k])
def copy_no_children(node):
 return deref(E.Element('R',add(copy.deepcopy(node))))
def master(m):
 return oi[m['master']]
def primitives(m,kind):
 return [c for c in (deref(n) for n in master(m).find('Clips')) if c.tag==kind+'Clip']
def media_stream(m,kind):
 c=primitives(m,kind)[0]
 source=deref(c.find('Clip/Source'))
 media=deref(source.find('.//Media'))
 return deref(media.find(kind+'Stream'))
def source_channels(m):
 result=[]
 for group,c in enumerate(primitives(m,'Audio')):
  for channel in c.findall('SecondaryContents/SecondaryContentItem'):
   result.append((c,deref(channel),group))
 return result
def configure_clip(trackitem,sub,clip,name,masterclip,start,duration,source_in,channel=None,group=0,raster=None):
 timing=trackitem.find('ClipTrackItem/TrackItem')
 setv(timing,'Start',start);setv(timing,'End',start+duration)
 sub.find('MasterClip').attrib=ref(masterclip)
 setv(sub,'Name',name);setv(sub,'OrigChGrp',group)
 setv(clip,'Clip/InPoint',source_in);setv(clip,'Clip/OutPoint',source_in+duration)
 used=clip.find('Clip/InUse')
 if used is not None:clip.find('Clip').remove(used)
 if channel is not None:
  setv(clip,'AudioChannelLayout','[{"channellabel":0}]')
  refs(clip.find('SecondaryContents'),'SecondaryContentItem',[ref(channel)])
 if raster:setv(trackitem,'FrameRect',raster)
def relink_native(m,kind,item,sub,clip,source,start,length,channel=None,group=0):
 sourceclip=source if source is not None else primitives(m,kind)[0]
 clip.find('Clip/Source').attrib=dict(sourceclip.find('Clip/Source').attrib)
 markers=sourceclip.find('Clip/MarkerOwner/Markers')
 existing=clip.find('Clip/MarkerOwner')
 if existing is not None:clip.find('Clip').remove(existing)
 if markers is not None:
  E.SubElement(E.SubElement(clip.find('Clip'),'MarkerOwner',Version='1'),'Markers',**markers.attrib)
 configure_clip(item,sub,clip,pathlib.Path(m['path']).name,master(m),start,length,0,channel,group,
  media_stream(m,'Video').findtext('FrameRect') if kind=='Video' else None)
template_item=next(x for x in r.findall('ClipProjectItem') if x.findtext('ProjectItem/Name')=='bAE Multicam Template')
template_key=template_item.get('ObjectUID')
seq_key=r.find('Sequence').get('ObjectUID')
stop=set()
for k in ['195','196','197','199','201','203','205','207','209','211']:
 for c in ri[k].findall('MasterClip'):stop.add(c.get('ObjectURef'))
for n in r.findall('SubClip'):
 stop.add(n.find('MasterClip').get('ObjectURef'))
for t in [*r.findall('VideoClip'),*r.findall('AudioClip')]:
 if t.get('ObjectID') not in ('71','72') and any(n.get('ObjectRef')==t.get('ObjectID') for n in r.findall('SubClip/Clip')):
  for child in t.iter():
   if child.get('ObjectRef'):stop.add(child.get('ObjectRef'))
def track_items(tr):
 return tr.find('ClipTrack/ClipItems/TrackItems')
def trim_list(parent,n):
 for child in list(parent)[n:]:parent.remove(child)
def panner(track,index):
 p=deref(track.find('AudioTrack/Panner'))
 setv(p,'.//Matrix',json.dumps([[0,[index]],[1,[index]]],separators=(',',':')))
def base(name,count,mc=True):
 g=clone_family([template_key],stop)
 item,seq,mc_master=g(template_key),g(seq_key),g('fe39fe13-8408-4eeb-9d61-01f0ca87adbf')
 setv(item,'ProjectItem/Name',name);setv(seq,'Name',name);setv(mc_master,'Name',name)
 if not mc:
  node=mc_master.find('Node');mc_master.remove(node)
  props=seq.find('Node/Properties')
  for child in list(props):
   if 'Multicam' in child.tag:props.remove(child)
 group=g('181')
 group_tracks=group.find('TrackGroup/Tracks')
 if count>len(group_tracks):raise ValueError(f'{name}: more than {len(group_tracks)} audio channels are not supported by this beta.')
 audio=[deref(x) for x in list(group_tracks)[:count]]
 trim_list(group_tracks,count)
 # The mixer also points to the template tracks. Keep both lists in sync.
 trim_list(g('230').find('Sources'),count)
 trim_list(mc_master.find('AudioComponentChains'),count)
 trim_list(g('73').find('ClipChannelVectors'),count)
 setv(group,'NumAdaptiveChannels',max(1,count))
 for i,t in enumerate(audio):panner(t,i)
 return g,item,seq,mc_master,audio
def adjust(g,seq,length,zero):
 for k in ['108','141']:setv(g(k),'OriginalDuration',length)
 setv(seq,'Node/Properties/MZ.ZeroPoint',zero)
 setv(seq,'Node/Properties/MZ.WorkOutPoint',length)
def item_graph(trackitem):
 sub=deref(trackitem.find('ClipTrackItem/SubClip'))
 return sub,deref(sub.find('Clip'))
def make_subtrack(kind,template,subtemplate,cliptemplate):
 item=copy_no_children(template);sub=copy_no_children(subtemplate);clip=copy_no_children(cliptemplate)
 item.find('ClipTrackItem/SubClip').attrib=ref(sub);sub.find('Clip').attrib=ref(clip)
 if kind=='Video':
  item.find('ClipTrackItem/ComponentOwner/Components').attrib=ref(copy_no_children(ri['208']))
 else:item.find('ClipTrackItem/ComponentOwner/Components').attrib=ref(copy_no_children(ri['194']))
 return item,sub,clip

def path_name(m):return pathlib.Path(m['path']).name
def start(m):return round(m['start']*T)
def duration(m):return round(m['duration']*T)
def frame(ticks):return round(ticks/F)*F
def to_sample(ticks):return round(ticks/S)*S
from matching import build_plan
takes=build_plan(o,oi,args[2])
def build_take(e):
 vs=e['v']
 origin=min(t for _,t in vs)
 video_last=max(frame(t-origin)+frame(duration(v)) for v,t in vs)
 sources=e['audio'] or [(e['primary'],vs[0][1])]
 placements=[]
 for media,position in sources:
  audio_in=to_sample(max(0,origin-position))
  audio_start=to_sample(max(0,position-origin))
  length=min(duration(media)-audio_in,video_last-audio_start)
  if length>0:
   placements.extend((media,source,channel,group,audio_start,audio_in,length)
                     for source,channel,group in source_channels(media))
 g,it,seq,msc,ats=base(e['name'],len(placements))
 adjust(g,seq,video_last,max(0,frame(origin)))
 setv(g('180'),'FrameRect',media_stream(e['primary'],'Video').findtext('FrameRect'))
 vt=g(r.find('VideoClipTrack').get('ObjectUID'))
 ti=g('190');sub,cl=item_graph(ti)
 relink_native(vs[0][0],'Video',ti,sub,cl,None,frame(vs[0][1]-origin),frame(duration(vs[0][0])))
 for index,(v,t) in enumerate(vs[1:],1):
  angle=copy_no_children(vt)
  setv(angle,'ClipTrack/Track/ID',index+2)
  for path in ['ClipTrack/Track/Index','ClipTrack/ClipItems/Index','ClipTrack/TransitionItems/Index']:
   setv(angle,path,index)
  ii,ss,cc=make_subtrack('Video',ri['190'],ri['209'],ri['238'])
  relink_native(v,'Video',ii,ss,cc,None,frame(t-origin),frame(duration(v)))
  refs(track_items(angle),'TrackItem',[ref(ii)])
  E.SubElement(g('180').find('TrackGroup/Tracks'),'Track',Index=str(index),**ref(angle))
 if len(vs)>1:setv(g('180'),'TrackGroup/NextTrackID',len(vs)+2)
 links=seq.find('PersistentGroupContainer/LinkContainer/Links')
 refs(links,'Link',[])
 active_audio=[]
 for t,(audio_source,source,channel,group,audio_start,audio_in,audio_duration) in zip(ats,placements):
  ti=deref(track_items(t)[0]); sub,cl=item_graph(ti)
  relink_native(audio_source,'Audio',ti,sub,cl,source,audio_start,audio_duration,channel,group)
  setv(cl,'Clip/InPoint',audio_in);setv(cl,'Clip/OutPoint',audio_in+audio_duration)
  active_audio.append(ref(ti))
 if len(active_audio)>1:
  link=g('178');refs(link.find('TrackItemGroup/TrackItems'),'TrackItem',active_audio)
  E.SubElement(links,'Link',Index='0',**ref(link))
 e.update(item=it,master=msc,g=g,head=min(frame(t-origin) for _,t in vs),
  tail=video_last,placements=placements)
 return it
def sequence(name,entries):
 count=max((len(e['placements']) for e in entries),default=0)
 g,it,seq,msc,ats=base(name,count,False)
 video=track_items(g(r.find('VideoClipTrack').get('ObjectUID')))
 refs(video,'TrackItem',[])
 for t in ats:refs(track_items(t),'TrackItem',[])
 links=seq.find('PersistentGroupContainer/LinkContainer/Links');refs(links,'Link',[])
 cursor=0
 for e in entries:
  span=e['tail']-e['head']; local=e['head']
  ti,sub,cl=make_subtrack('Video',ri['190'],ri['209'],ri['238'])
  cl.find('Clip/Source').attrib=ref(e['g']('141'))
  markers=cl.find('Clip/MarkerOwner')
  if markers is not None:cl.find('Clip').remove(markers)
  setv(cl,'Clip/Node/Properties/asl.clip.label.name','BE.Prefs.LabelColors.5')
  configure_clip(ti,sub,cl,e['name'],e['master'],cursor,span,local,raster=e['g']('180').findtext('FrameRect'))
  E.SubElement(video,'TrackItem',Index=str(len(video)),**ref(ti))
  linked=[ref(ti)]
  for t,(m,source,channel,group,audio_start,audio_in,audio_duration) in zip(ats,e['placements']):
   sound_in=max(0,local-audio_start)
   sound_start=max(0,audio_start-local)
   sound_len=min(span-sound_start,audio_duration-sound_in)
   if sound_len<=0:continue
   ii,ss,cc=make_subtrack('Audio',ri['183'],ri['195'],ri['231'])
   cc.find('Clip/Source').attrib=dict(source.find('Clip/Source').attrib)
   markers=cc.find('Clip/MarkerOwner/Markers'); srcmarker=source.find('Clip/MarkerOwner/Markers')
   if srcmarker is not None:markers.attrib=dict(srcmarker.attrib)
   else:cc.find('Clip').remove(cc.find('Clip/MarkerOwner'))
   configure_clip(ii,ss,cc,path_name(m),master(m),cursor+sound_start,sound_len,sound_in+audio_in,channel,group)
   clips=track_items(t)
   E.SubElement(clips,'TrackItem',Index=str(len(clips)),**ref(ii))
   linked.append(ref(ii))
  if len(linked)>1:
   link=copy_no_children(ri['178'])
   refs(link.find('TrackItemGroup/TrackItems'),'TrackItem',linked)
   E.SubElement(links,'Link',Index=str(len(links)),**ref(link))
  cursor+=span
 adjust(g,seq,cursor,0)
 return it
def folder_item(name,items):
 template=r.find('BinProjectItem')
 result=copy_no_children(template)
 setv(result,'ProjectItem/Name',name)
 refs(result.find('ProjectItemContainer/Items'),'Item',[ref(x) for x in items])
 return result
old_objects=set(oi)
multis=[build_take(e) for e in takes]
master_timeline=sequence('MASTER SYNC TIMELINE',takes)
scenes=collections.defaultdict(list)
for take in takes:
 if take['scene']:scenes[take['scene']].append(take)
scene_items=[sequence(f'Scene {k}',scenes[k]) for k in sorted(scenes,key=lambda k:(not k.isdecimal(),int(k) if k.isdecimal() else k))]
root_items=o.find('RootProjectItem/ProjectItemContainer/Items')
if root_items is None:raise ValueError('Could not locate the input project bins.')
props=o.find("Project[@ObjectID='1']/Node/Properties")
if props is not None:
 for n in list(props):
  if n.tag.startswith('MZ.PrefixKey.OpenSequenceGuidList.'):props.remove(n)
 master_source=deref(deref(master_timeline.find('MasterClip')).find('Clips/Clip[2]'))
 sequence_id=deref(master_source.find('Clip/Source')).find('SequenceSource/Sequence').get('ObjectURef')
 E.SubElement(props,'MZ.PrefixKey.OpenSequenceGuidList.1').text=sequence_id

folders=[folder_item('MULTICAMS',multis)]
if scene_items:folders.append(folder_item('SCENES',scene_items))
for node in [master_timeline,*folders]:
 E.SubElement(root_items,'Item',Index=str(len(root_items)),**ref(node))
# Save only objects reachable from the root project and the application settings.
pending=[x for x in o if not x.get('ObjectID') and not x.get('ObjectUID')]
visited=set()
while pending:
 node=pending.pop()
 for child in node.iter():
  key=child.get('ObjectRef') or child.get('ObjectURef')
  if key and key not in visited:
   if key not in oi:
    if (node.get('ObjectID') or node.get('ObjectUID')) in old_objects:continue
    raise ValueError((node.tag,key))
   visited.add(key);pending.append(oi[key])
for node in list(o):
 key=node.get('ObjectID') or node.get('ObjectUID')
 if key and key not in visited and key not in old_objects:o.remove(node)

output=pathlib.Path(args[3])
if output.parent.resolve()!=pathlib.Path(args[1]).resolve().parent:
 raise ValueError('Save next to the input project so relative media links work.')
if output.suffix.lower()!='.prproj':raise ValueError('Output must use the .prproj extension.')
from tempfile import NamedTemporaryFile
with NamedTemporaryFile(dir=output.parent,delete=False) as tmp:
 temp=pathlib.Path(tmp.name)
try:
 with gzip.open(temp,'wb',compresslevel=5) as f:
  f.write(E.tostring(o,encoding='utf-8',xml_declaration=True))
 if sys.platform=='emscripten':
  if output.exists():raise FileExistsError(output)
  temp.rename(output)
 else:
  os.link(temp,output)
finally:temp.unlink(missing_ok=True)
print(f'Saved {len(multis)} multicams and {len(scene_items)} scene timelines to {output.name}.')
