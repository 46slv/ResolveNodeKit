
"""PSD2Fusion layout-only adapter for its generated .comp grammar.

Reuses the PSD2Fusion v0.5.3 canvas rail parser/placement and existing
ResolveNodeKit semantic planner. Live folder annotations are fixed-size and
retain their original identity; only canvas positions are computed.
"""
from __future__ import annotations
import collections, dataclasses, json, re
try:
    from .semantic import SemanticEdge, SemanticPolicy, build_snapshot, plan_scope
except ImportError:
    from resolve_node_kit.fusion.semantic import SemanticEdge, SemanticPolicy, build_snapshot, plan_scope

from .expanded_layout import Extent, pack, enclosing_view, fits_view, overlaps

VERSION='live-layout-native-2'
UPSTREAM_COMMIT='fa941c6ea81685af0bd4e5f3472aedc9fb19acb7'
UPSTREAM_BLOB='59445aef319f4bdc1e38aca70af11aa405f55922'
NUMBER=r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?'
SOURCE=re.compile(r'SourceOp\s*=\s*"([A-Za-z_]\w*)"')
TOKENS=re.compile(r'"(?:\\.|[^"\\])*"|[{}]')

@dataclasses.dataclass
class Node:
    name:str; reg:str; parent:str|None; old:tuple[float,float]
    span:tuple[int,int]; outputs:list[str]; inputs:list[tuple[str,str]]

def _brace_pairs(s):
    pairs={}; stack=[]
    for m in TOKENS.finditer(s):
        x=m.group()
        if x=='{':stack.append(m.start())
        elif x=='}':
            if not stack:raise ValueError('Unbalanced composition braces')
            pairs[stack.pop()]=m.start()
    if stack:raise ValueError('Unbalanced composition braces')
    return pairs

def parse(s):
    """Parse only the generated format; edit offsets are exclusively ViewInfo.Pos."""
    pairs=_brace_pairs(s);nodes={};scopes=collections.defaultdict(list)
    def section(start,end,indent,key):
        pat=re.compile(r'^'+re.escape(indent+key)+r'\s*=\s*(?:ordered\(\)\s*)?\{',re.M)
        hits=list(pat.finditer(s,start,end))
        if len(hits)>1:raise ValueError('Ambiguous section '+key)
        if not hits:return None
        a=hits[0].end()-1;b=pairs[a]
        if b>end:raise ValueError('Malformed section '+key)
        return a,b
    def tool_table(tab,parent,indent):
        a,b=tab;toolindent=indent+'\t'
        pat=re.compile(r'^'+re.escape(toolindent)+r'([A-Za-z_]\w*)\s*=\s*([A-Za-z_][\w.]*)\s*\{',re.M)
        for m in pat.finditer(s,a+1,b):
            n,reg=m.group(1),m.group(2);start=m.end()-1;end=pairs[start];inner=toolindent+'\t'
            # Folder annotations are not processing nodes or canvas edges.
            if reg=='Underlay':continue
            if n in nodes:raise ValueError('Duplicate tool '+n)
            pm=re.compile(r'^'+re.escape(inner)+r'ViewInfo\s*=\s*(?:OperatorInfo|GroupInfo|StickyNoteInfo|PipeRouterInfo)\s*\{\s*Pos\s*=\s*\{\s*('+NUMBER+r')\s*,\s*('+NUMBER+r')\s*\}',re.M)
            ps=list(pm.finditer(s,start,end))
            if not ps and reg in {'LUTBezier','BezierSpline','AudioDisplay'}:continue
            if len(ps)!=1:raise ValueError('Expected one view position '+n)
            pos=ps[0];links=[];outs=[]
            ins=section(start,end,inner,'Inputs')
            if ins:
                ip=re.compile(r'^'+re.escape(inner+'\t')+r'(?:([A-Za-z_]\w*)|\["([^"]+)"\])\s*=\s*(?:Input|InstanceInput)\s*\{',re.M)
                for im in ip.finditer(s,ins[0]+1,ins[1]):
                    ia=im.end()-1;ib=pairs[ia]
                    for so in SOURCE.findall(s,ia,ib):
                        links.append((so,im.group(1) or im.group(2)))
            os=section(start,end,inner,'Outputs')
            if os:outs=SOURCE.findall(s,os[0],os[1])
            node=Node(n,reg,parent,(float(pos.group(1)),float(pos.group(2))),(pos.start(1),pos.end(2)),outs,links)
            nodes[n]=node;scopes[parent].append(n)
            sub=section(start,end,inner,'Tools')
            if sub:tool_table(sub,n,inner)
    main=section(0,len(s),'\t','Tools')
    if not main:raise ValueError('Not a generated Composition Tools table')
    tool_table(main,None,'\t')
    if not nodes:raise ValueError('No tools')
    # Refuse a format with additional node positions outside recognized tool sections.
    allpos=list(re.finditer(r'ViewInfo\s*=\s*(?:OperatorInfo|GroupInfo|StickyNoteInfo|PipeRouterInfo)\s*\{\s*Pos\s*=\s*\{\s*('+NUMBER+r')\s*,\s*('+NUMBER+r')\s*\}',s))
    if len(allpos)!=len(nodes):raise ValueError(f'Unparsed ViewInfo positions: {len(allpos)} != {len(nodes)}')
    return nodes,dict(scopes)

def _edge_kind(pin):
    p=pin.lower()
    if p=='background':return 'background'
    if p=='foreground' or re.fullmatch(r'layer\d+\.foreground',p):return 'foreground'
    if 'mask' in p or 'matte' in p:return 'mask'
    return 'other'

def _scope_graph(nodes,names):
    own=set(names);edges=[];inc={n:[] for n in names};out={n:[] for n in names}
    def project(n):
        # A generated .comp can link directly to a descendant inside a
        # GroupOperator. The visible parent scope must treat that dependency as
        # the group box, never misclassify a live group as disconnected.
        while n in nodes and n not in own:
            n=nodes[n].parent
        return n if n in own else None
    pairs={}
    for t,node in nodes.items():
        dst=project(t)
        if not dst:continue
        for source,pin in node.inputs:
            src=project(source)
            if src and src!=dst:
                k=_edge_kind(pin);pair=(src,dst)
                # Prefer the direct recipient's explicit Background/FG/mask;
                # otherwise retain the bridge kind only for layout planning.
                priority=2 if t==dst else 1
                existing=pairs.get(pair)
                if not existing or priority>existing[1]:pairs[pair]=(k,priority)
    for (src,dst),(kind,_) in pairs.items():
        edges.append(SemanticEdge(src,dst,kind));inc[dst].append(src);out[src].append(dst)
    return edges,inc,out

def _ancestors(sinks,inc):
    x=set();q=list(sinks)
    while q:
        n=q.pop()
        if n in x:continue
        x.add(n);q.extend(inc[n])
    return x

def _component_layout(parts, inc, out, original_order):
    rem=set(parts);comp=[]
    while rem:
        seed=min(rem,key=original_order.get);q=[seed];found=set()
        while q:
            n=q.pop()
            if n in found:continue
            found.add(n);q.extend(x for x in inc[n]+out[n] if x in rem)
        rem-=found;comp.append(found)
    return comp

def _layout_scope(nodes,scope,names):
    edges,inc,out=_scope_graph(nodes,names);order={n:i for i,n in enumerate(names)}
    sinks=[n for n in names if nodes[n].reg.lower() in ('mediaout','saver')]
    if scope is not None:
        explicit=[n for n in nodes[scope].outputs if n in names]
        if explicit:sinks=explicit
    if not sinks:
        outputs=[n for n in names if not out[n]]
        sinks=[max(outputs,key=lambda n:(len(_ancestors([n],inc)),order[n]))] if outputs else []
    if not sinks:raise ValueError('No reachable output in '+str(scope))
    # Live compositions can contain multiple output/saver branches. Select the
    # most-connected MediaOut rail; preserve remaining components as branches.
    if len(sinks)>1:
        sinks=[max(sinks,key=lambda n:(nodes[n].reg.lower()=='mediaout' and bool(inc[n]),len(_ancestors([n],inc)),order[n]))]
    live=_ancestors(sinks,inc)
    # A scope-local pure NodeKit semantic planner is reused exactly to identify
    # horizontal canvas path. Detached hidden PSD branches cannot become backbone.
    snapshot=build_snapshot([n for n in names if n in live],
      [e for e in edges if e.source in live and e.target in live],
      reg_ids={n:nodes[n].reg for n in live},
      group_names=[n for n in live if nodes[n].reg=='GroupOperator'])
    try:
        plan=plan_scope(None,snapshot,SemanticPolicy(),{})
        spine=plan.backbone
        columns={n:v.column for n,v in plan.placements.items()}
    except KeyError:
        spine=[max(sinks,key=lambda n:(len(_ancestors([n],inc)),order[n]))]
        columns=order
    if not spine or spine[-1] not in sinks:raise ValueError('NodeKit backbone not rooted in selected output')
    # PSD Merge Background is the accumulated cel/composite. A long Loader
    # chain must never take over that horizontal rail. Use the NodeKit-selected
    # path where it agrees, and constrain receiver choice at native Merge.
    # ApplyPixelMask is the documented exception: Merge(In) foreground is the
    # censored artwork; background is its mask.
    preferred={b:a for a,b in zip(spine,spine[1:])}
    here=spine[-1];rev=[here]
    while inc[here]:
        n=nodes[here];ps=[(e.source,e.kind) for e in edges if e.target==here]
        pin='foreground' if n.name.startswith(('ApplyPixelMask','ClipMatte')) else 'background' if n.reg in ('Merge','MultiMerge','ChannelBoolean') else 'other'
        direct=[a for a,p in ps if p.lower()==pin]
        nxt=direct[0] if direct else preferred.get(here)
        if nxt not in inc[here]:
            nxt=max(inc[here],key=lambda a:(len(_ancestors([a],inc)),-order[a]))
        if nxt in rev:raise ValueError('Cycle on canvas rail')
        rev.append(nxt);here=nxt
    spine=list(reversed(rev))
    spine_set=set(spine);owner={};edgekind={(e.source,e.target):e.kind for e in edges}
    def claim(n,center):
        if n in spine_set or n in owner:return
        owner[n]=center
        for p in inc[n]:claim(p,center)
    for n in spine:
        for p in inc[n]:claim(p,n)
    if set(owner)|spine_set!=live:raise ValueError('Unexpected reachable component not assigned')
    positions={};cursor=0.0;cross=0
    for center in spine:
        home={n for n in owner if owner[n]==center};rank={};lanes={}
        def height(n,active=None):
            if n in rank:return rank[n]
            active=set() if active is None else active
            if n in active:raise ValueError('Cycle')
            children=[x for x in out[n] if x in home]
            rank[n]=max([1 if center in out[n] else 0]+[1+height(v,active|{n}) for v in children])
            if rank[n]<1:rank[n]=1
            return rank[n]
        for n in home:height(n)
        for h in sorted(set(rank.values())):
            staged=[n for n in home if rank[n]==h]
            used=set()
            def wanted(n):
                direct=edgekind.get((n,center),'')
                if h==1:
                    return 0 if direct=='foreground' else 1 if direct=='mask' else 0
                follows=[lanes[ch] for ch in out[n] if ch in lanes]
                return int(round(sum(follows)/len(follows))) if follows else 0
            staged.sort(key=lambda n:(0 if edgekind.get((n,center))=='foreground' else 1 if edgekind.get((n,center))=='mask' else 2, wanted(n),columns.get(n,order[n])))
            for n in staged:
                desired=wanted(n);candidates=[desired]
                for i in range(1,len(staged)+2):candidates.extend((desired+i,desired-i))
                lane=next(x for x in candidates if x not in used)
                used.add(lane);lanes[n]=lane
        lo=min([0]+list(lanes.values()));hi=max([0]+list(lanes.values()))
        # Each lane is one visible node-width plus separation. Rail anchors
        # remain at y=0; rank counts producer distance so inputs run downward.
        x=cursor-lo*1.65
        positions[center]=(x,0.0)
        for n in home:positions[n]=(x+lanes[n]*1.65,-rank[n]*2.15)
        cursor=x+hi*1.65+2.15
    for e in edges:
        if e.source in owner and e.target in owner and owner[e.source]!=owner[e.target]:cross+=1
    # Detached hidden layers remain visible/editable as separate lower components.
    # Use the existing graph adjacency; topological order per disconnected cluster.
    dx=0.0;dy=3.0;row_height=0.0
    for comp in _component_layout(set(names)-live,inc,out,order):
        levels={};pending=set(comp)
        while pending:
            ready=sorted((n for n in pending if not any(p in pending for p in inc[n])),key=order.get)
            if not ready:raise ValueError('Detached cycle')
            for n in ready:levels[n]=max([levels[p]+1 for p in inc[n] if p in levels] or [0]);pending.remove(n)
        bylevel=collections.defaultdict(list)
        for n in sorted(comp,key=order.get):bylevel[levels[n]].append(n)
        width=(max(levels.values())+1)*1.85;height=max(map(len,bylevel.values()))*2.15
        if dx and dx+width>max(cursor,12.0):dx=0;dy+=max(3.,row_height+1);row_height=0.0
        for level,row in bylevel.items():
            for i,n in enumerate(row):positions[n]=(dx+level*1.85,dy+i*2.15)
        dx+=width+2.15;row_height=max(row_height,height)
    if set(positions)!=set(names) or len(set(positions.values()))!=len(names):raise ValueError('Missing/overlapping placements')
    # Real CDS calibration: serialized Fusion x spacing 110 per flow grid,
    # y 33 per flow grid; 55/16.17 are the measured half-node offsets.
    raw={n:(round(55+px*110,3),round(16.17+py*33,3)) for n,(px,py) in positions.items()}
    return raw,spine,edges,cross

def _read_underlays(src):
    pairs=_brace_pairs(src);items=[]
    pat=re.compile(r'^\t\t([A-Za-z_]\w*)\s*=\s*Underlay\s*\{',re.M)
    for match in pat.finditer(src):
        end=pairs[match.end()-1]+1
        if src[end:end+1]==',':end+=1
        if src[end:end+1]=='\n':end+=1
        block=src[match.start():end]
        comment=re.search(r'Comments\s*=\s*Input\s*\{\s*Value\s*=\s*("(?:\\.|[^"\\])*")',block)
        shape=re.search(r'(Pos\s*=\s*\{\s*)('+NUMBER+r')\s*,\s*('+NUMBER+r')(\s*\}\s*,\s*Size\s*=\s*\{\s*)('+NUMBER+r')\s*,\s*('+NUMBER+r')(\s*\})',block)
        if not shape:raise ValueError('Unrecognized Underlay geometry '+match.group(1))
        note=json.loads(comment.group(1)) if comment else '';prefix='PSD folder: '
        path=note[len(prefix):].split(';',1)[0] if note.startswith(prefix) else match.group(1)
        x,y,w,h=map(float,(shape.group(2),shape.group(3),shape.group(5),shape.group(6)))
        items.append({'name':match.group(1),'path':path,'psd_folder':note.startswith(prefix),'span':(match.start(),end),'block':block,'shape':shape,'left':x-w/2,'right':x+w/2,'y':y,'h':h})
    if not items:raise ValueError('No recognized top-level Underlays')
    return items


def group_geometry(src,n,pairs=None):
    pairs=_brace_pairs(src) if pairs is None else pairs
    start=src.rfind('ViewInfo = GroupInfo',0,n.span[0])
    if start<0:raise ValueError('Missing GroupInfo: '+n.name)
    brace=src.index('{',start,n.span[0]);end=pairs[brace]+1
    view=src[start:end]
    match=re.search(r'Size\s*=\s*\{\s*('+NUMBER+r')\s*,\s*('+NUMBER+r')\s*,\s*('+NUMBER+r')\s*,\s*('+NUMBER+r')\s*\}',view)
    if not match:raise ValueError('Missing native GroupInfo Size: '+n.name)
    return tuple(map(float,match.groups())), (start,end), view

def live_plan(src):
    """Reserve each full expanded GroupInfo rectangle.  A legacy group window
    may be too small: plan a new frame, never pretend SetPos resizes it."""
    nodes,scopes=parse(src)
    items=_read_underlays(src) if re.search(r'^\t\t[A-Za-z_]\w*\s*=\s*Underlay\s*\{',src,re.M) else []
    pairs=_brace_pairs(src);groups={n:group_geometry(src,v,pairs)[0] for n,v in nodes.items() if v.reg=='GroupOperator'}
    extents={n:Extent.group(groups[n]) if n in groups else Extent() for n in nodes}
    result=[]; metrics=[]; new_sizes={}
    for scope,names in reversed(list(scopes.items())):
        xy,spine,edges,cross=_layout_scope(nodes,scope,names)
        if scope is None and items:
            xy,boxes=_pack_live_fixed(nodes,names,xy,items,spine)
        labels={}
        if scope is None and items:
            for n,(x,y) in xy.items():
                hits=[i for i,(bx,by) in boxes.items()
                      if abs(x-bx)<=(items[i]["right"]-items[i]["left"])/2
                      and by<=y<=by+items[i]["h"]]
                if len(hits)>1:raise ValueError("Ambiguous packed Underlay")
                labels[n]=hits[0] if hits else None
        xy=_reduce_crossings(xy,edges,spine,labels)
        old={n:nodes[n].old for n in names};own={n:extents[n] for n in names}
        preserved=False
        if scope is None and items:
            if groups:raise ValueError('Mixed GroupOperator/Underlay: use the native Group layout without annotation reflow')
            fixed=_preserve_if_readable(nodes,names,items,spine)
            if fixed is not None and _cross_count(edges,old)<_cross_count(edges,xy):
                xy=old;boxes=fixed;preserved=True
            for i,it in enumerate(items):
                x=(it["left"]+it["right"])/2
                result.append(dict(name=it["name"],parent="",reg="Underlay",
                    old=[x,it["y"]],new=list(boxes[i]),size=[it["right"]-it["left"],it["h"]]))
        elif groups:
            # Reserve actual saved expanded window extents, including nested
            # view frames. Current group bounds may be asymmetric after resize.
            old_good=not overlaps(old,own,12.) and _preserve_if_readable(nodes,names,[],spine) is not None
            if scope in groups:old_good=old_good and fits_view(old,own,groups[scope],8.)
            if old_good and not any(n in new_sizes for n in names):
                xy=old;preserved=True
            else:
                # Keep the established semantic grouping/wiring, stretch only
                # the position grid. This also handles overlapping sibling groups.
                xy=pack(xy,own,xy[spine[0]][1])
                if scope in groups:
                    xy,need=enclosing_view(xy,own);w,h,_,_=groups[scope]
                    if need[0]>w+.01 or need[1]>h+.01:
                        new_sizes[scope]=need;extents[scope]=Extent.group(need)
                    else:
                        # Center within existing native view, including margin.
                        assert fits_view(xy,own,groups[scope])
                if overlaps(xy,own):raise ValueError('Expanded rectangles overlap: '+str(scope))
        elif scope is None and not items and _preserve_if_readable(nodes,names,[],spine) is not None and _cross_count(edges,old)<=_cross_count(edges,xy):
            xy=old;preserved=True
        if any(xy[a][0]>=xy[b][0] for a,b in zip(spine,spine[1:])):
            raise ValueError("Canvas rail not left-to-right")
        if len({xy[n] for n in names})!=len(names):
            raise ValueError("Overlapping positions")
        def cost(pos):
            return sum(abs(pos[e.source][0]-pos[e.target][0])/110+
                       abs(pos[e.source][1]-pos[e.target][1])/33 for e in edges)
        metrics.append(dict(scope=scope or "",nodes=len(names),main_rail=spine,
            rail_same_y=max(xy[n][1] for n in spine)-min(xy[n][1] for n in spine)<=33,
            preserved_readable_positions=preserved,
            before=cost(old),after=cost(xy),crossings_before=_cross_count(edges,old),
            crossings_after=_cross_count(edges,xy),expanded_rectangle_overlaps=len(overlaps(xy,own))))
        result.extend(dict(name=n,parent=scope or "",reg=nodes[n].reg,
                           old=list(nodes[n].old),new=list(xy[n])) for n in names)
    return dict(rows=result,scopes=list(reversed(metrics)),group_sizes={k:list(v) for k,v in new_sizes.items()})

def resized_copy(src,plan):
    """Prepare a layout-only alternate comp because the public live SetPos
    seam cannot resize GroupInfo. Never apply to/delete the source comp."""
    nodes,scopes=parse(src);pairs=_brace_pairs(src);edits=[];sizes=plan['group_sizes']
    if any(r['reg']=='Underlay' for r in plan['rows']):raise ValueError('Resize-copy does not support mixed annotations')
    rows={r['name']:r for r in plan['rows']};assert set(rows)==set(nodes)
    for name,n in nodes.items():
        x,y=rows[name]['new']
        if name not in sizes:
            edits.append((*n.span,f'{x:.3f}, {y:.3f}'));continue
        _,span,view=group_geometry(src,n,pairs);w,h,ax,ay=sizes[name]
        # Preserve all other view flags, including expanded state, and use
        # the same local coordinate convention as generated PSD2Fusion groups.
        view=re.sub(r'Pos\s*=\s*\{[^{}]*\}',f'Pos = {{ {x:.3f}, {y:.3f} }}',view,count=1)
        view=re.sub(r'Size\s*=\s*\{[^{}]*\}',f'Size = {{ {w:.3f}, {h:.3f}, {ax:.3f}, {ay:.4f} }}',view,count=1)
        view=re.sub(r'\bScale\s*=\s*'+NUMBER,'Scale = 1',view,count=1)
        view=re.sub(r'\bOffset\s*=\s*\{[^{}]*\}','Offset = { 0, 0 }',view,count=1)
        edits.append((*span,view))
    out=src
    for a,b,v in sorted(edits,reverse=True):out=out[:a]+v+out[b:]
    return out

def _preserve_if_readable(nodes,names,items,spine):
    """A well-arranged rail must not be worsened to 'do something'."""
    pos={n:nodes[n].old for n in names}
    if max(pos[n][1] for n in spine)-min(pos[n][1] for n in spine)>33:
        return None
    if any(pos[a][0]>=pos[b][0] for a,b in zip(spine,spine[1:])):
        return None
    if any(abs(pos[a][0]-pos[b][0])<110 and abs(pos[a][1]-pos[b][1])<33
           for i,a in enumerate(names) for b in names[i+1:]):
        return None
    boxes={}
    for i,it in enumerate(items):
        members=[n for n,(x,y) in pos.items() if it["left"]<=x<=it["right"] and
                 (it.get("psd_folder") or it["y"]<=y<=it["y"]+it["h"])]
        x=(it["left"]+it["right"])/2
        if not members:boxes[i]=(x,it["y"]);continue
        ys=[pos[n][1] for n in members]
        if max(ys)-min(ys)+40>it["h"]:return None
        boxes[i]=(x,min(ys)-20.)
    return boxes

def _pack_live_fixed(nodes,names,coords,items,spine):
    # Same ownership extraction as PSD2Fusion's formatted graph; do not
    # infer anything from names, only the old annotation geometry.
    member={}
    for name in names:
        x,y=nodes[name].old
        hits=[i for i,v in enumerate(items) if v["left"]<=x<=v["right"] and
              (v.get("psd_folder") or v["y"]<=y<=v["y"]+v["h"])]
        if len(hits)>1:
            raise ValueError("Overlapping Underlays: ambiguous member "+name)
        if hits:member[name]=hits[0]
    groups=collections.defaultdict(list)
    for n,i in member.items():groups[i].append(n)
    # Empty annotations are kept, positioned as independent existing boxes.
    ordered=sorted(names,key=lambda n:(nodes[n].old[0],nodes[n].old[1],n))
    segments=[];seen=set();loose=[]
    for n in ordered:
        i=member.get(n)
        if i is None:loose.append(n);continue
        if i in seen:continue
        if loose:segments.append((None,loose));loose=[]
        segments.append((i,groups[i]));seen.add(i)
    if loose:segments.append((None,loose))
    segments.extend((i,[]) for i in range(len(items)) if i not in seen)
    # Conservative native pixel-space grid, preserves ordinary node width
    # (110) and height (33) plus clear separation.
    xgap=165.;ygap=70.;mx=65.;my=35.;cursor=55.;packed={};boxes={}
    for i,segment in segments:
        if i is None:
            left=min(coords[n][0] for n in segment)
            for n in segment:packed[n]=(round(cursor+coords[n][0]-left,3),coords[n][1])
            cursor=max(packed[n][0] for n in segment)+220.
            continue
        it=items[i];w=it["right"]-it["left"];h=it["h"]
        if not segment:
            boxes[i]=(cursor+w/2,it["y"]);cursor+=w+220.;continue
        cols=max(1,int((w-2*mx)//xgap)+1);rows=max(1,int((h-2*my)//ygap)+1)
        if w<2*mx or h<2*my or cols*rows<len(segment):
            raise ValueError("Existing Underlay too small for readable layout: "+it["name"])
        # Keep the measured desired x column ordering. Each original column
        # folds down over rows (or across a new column when full). Rail nodes
        # occupy row zero, other nodes use the higher visually separated rows.
        byx=collections.defaultdict(list)
        for n in segment:byx[coords[n][0]].append(n)
        slots={};col=0
        for x,colnodes in sorted(byx.items()):
            ordered_col=sorted(colnodes,key=lambda n:(0 if n in spine else 1,-coords[n][1],n))
            for j,n in enumerate(ordered_col):
                slots[n]=(col+j//rows,j%rows)
            col+=int((len(ordered_col)+rows-1)//rows)
        # Dense fallback only when desired x columns exceed the original box.
        # Pack in original semantic-column order, while retaining distinct
        # rail columns. This is a constrained layout, never a resize.
        if col>cols:
            slots={};taken=set();last_rail=-1;col=0
            key=lambda n:(coords[n][0],0 if n in spine else 1,-coords[n][1],n)
            for n in sorted(segment,key=key):
                if n in spine:
                    options=[(c,0) for c in range(last_rail+1,cols) if (c,0) not in taken]
                else:
                    options=[(c,r) for c in range(cols) for r in range(rows)
                             if (c,r) not in taken and (r!=0 or c<=last_rail)]
                    if not options:options=[(c,r) for c in range(cols) for r in range(rows) if (c,r) not in taken]
                if not options:raise ValueError("Fixed Underlay cannot fit rail "+it["name"])
                chosen=options[0];slots[n]=chosen;taken.add(chosen)
                if n in spine:last_rail=chosen[0]
        for n,(col,row) in slots.items():
            packed[n]=(round(cursor+mx+col*xgap,3),round(16.17-row*ygap,3))
        ys=[packed[n][1] for n in segment];xs=[packed[n][0] for n in segment]
        if max(xs)-min(xs)>w-2*mx+.001 or max(ys)-min(ys)>h-2*my+.001:
            raise ValueError("Fixed Underlay fit failed")
        boxes[i]=(round(cursor+w/2,3),round(min(ys)-my,3))
        cursor+=w+220.
    if set(packed)!=set(names) or len(set(packed.values()))!=len(names):
        raise ValueError("Missing/overlapping live placements")
    return packed,boxes

def _edge_cross(e,f,coords):
    if len({e.source,e.target,f.source,f.target})<4:return 0
    a,b=coords[e.source],coords[e.target];c,d=coords[f.source],coords[f.target]
    def orient(a,b,c):return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    return int(orient(a,b,c)*orient(a,b,d)<0 and orient(c,d,a)*orient(c,d,b)<0)

def _cross_count(edges,coords):
    return sum(_edge_cross(e,f,coords) for i,e in enumerate(edges) for f in edges[i+1:])

def _reduce_crossings(coords,edges,spine,labels):
    """Swap existing slots only within a row/folder, never move the rail."""
    result=dict(coords);groups=collections.defaultdict(list);incident=collections.defaultdict(set)
    for n,(x,y) in coords.items():
        if n not in spine:groups[(labels.get(n),y)].append(n)
    for i,e in enumerate(edges):
        incident[e.source].add(i);incident[e.target].add(i)
    def score(affected):
        crossing=0;wire=0.
        for i in affected:
            e=edges[i];a=result[e.source];b=result[e.target]
            wire+=abs(a[0]-b[0])/110+abs(a[1]-b[1])/33
            for j,f in enumerate(edges):
                if i==j or (j in affected and j<i):continue
                crossing+=_edge_cross(e,f,result)
        return crossing,round(wire,8)
    # Deterministic bounded passes prevent large live graphs from stalling.
    if len(edges)>350:return result
    for sweep in range(3):
        changed=False
        for group in groups.values():
            order=sorted(group,key=lambda n:(result[n][0],n))
            for k,a in enumerate(order):
                for b in order[k+1:]:
                    affected=incident[a]|incident[b]
                    if not affected:continue
                    before=score(affected);result[a],result[b]=result[b],result[a]
                    if score(affected)<before:changed=True
                    else:result[a],result[b]=result[b],result[a]
        if not changed:break
    return result
