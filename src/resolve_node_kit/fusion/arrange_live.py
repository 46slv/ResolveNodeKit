"""Live MultiMerge / Underlay arrangement for the single Arrange Nodes menu.

Uses the proven PSD2Fusion layout rail planner and native FlowView coordinates.
Only display positions are written, in one host undo transaction.  Existing
Underlays are translated with their current size; no tool is recreated.
"""
from __future__ import annotations

import collections
import hashlib
import json
import math
from pathlib import Path
import re
import tempfile
import time

from . import psd_layout


def use_live_layout(comp):
    """The regular NodeKit product route remains unchanged for other graphs."""
    try: tools=comp.GetToolList(False)
    except (TypeError,AttributeError):
        try: tools=comp.GetToolList()
        except AttributeError: return False
    if tools is None:return False
    return any(a.get("TOOLS_RegID") in {"MultiMerge","Underlay"} or
               (a.get("TOOLS_RegID")=="GroupOperator" and str(a.get("TOOLS_Name","")).startswith("FolderGroup"))
               for a in (t.GetAttrs() for t in (tools.values() if isinstance(tools,dict) else tools)))


def active_target(g):
    r=g.get("resolve")
    if r is None and g.get("bmd") is not None:
        r=g["bmd"].scriptapp("Resolve")
    if r is None:
        import DaVinciResolveScript as d
        r=d.scriptapp("Resolve")
    if r is None or r.GetCurrentPage()!="fusion":
        raise RuntimeError("Open the Fusion page first")
    p=r.GetProjectManager().GetCurrentProject()
    if p is None or p.IsRenderingInProgress():
        raise RuntimeError("No idle current project")
    t=p.GetCurrentTimeline()
    item=t.GetCurrentVideoItem() if t else None
    if not item:
        raise RuntimeError("No current Fusion timeline item")
    matches=[]
    for i in range(1,item.GetFusionCompCount()+1):
        c=item.GetFusionCompByIndex(i)
        v=c.GetViewList() if c else None
        if v and v.get("FlowView") is not None:
            matches.append((i,c))
    if len(matches)!=1:
        raise RuntimeError("Exactly one current Fusion FlowView required")
    index,c=matches[0]
    return r,p,t,item,index,c


def identity(target):
    _,p,t,item,index,_=target
    return (p.GetUniqueId(),t.GetUniqueId(),item.GetUniqueId(),index)


def normalize_for_plan(s):
    """Aliases are planning-only; leave all noncanvas modifiers untouched."""
    # Host-generated AudioDisplay has no drawable coordinate.
    s=re.sub(r"^\t\t(?:Left|Right)\s*=\s*AudioDisplay\s*\{[^{}]*\},\r?\n","",s,flags=re.M)
    pairs=psd_layout._brace_pairs(s); aliases={}; edits=[]
    def visit(tab,indent):
        start,end=tab; child=indent+"\t"
        pat=re.compile(r"^"+re.escape(child)+r'(?:([A-Za-z_]\w*)|\["([^"\\]+)"\])\s*=\s*([A-Za-z_][\w.]*)\s*\{',re.M)
        for m in pat.finditer(s,start+1,end):
            a=m.end()-1;b=pairs[a]
            # Resolve exports a native MediaOut as Saver with Index, even
            # though runtime TOOLS_RegID is MediaOut. Use its real type for
            # semantic rail and host identity checking.
            if m.group(3)=="Saver":
                body=s[a:b]
                if re.search(r'\bIndex\s*=\s*Input\s*\{\s*Value\s*=\s*"?\d+"?',body):
                    edits.append((m.start(3),m.end(3),"MediaOut"))
            if m.group(2) is not None:
                name=m.group(2);alias=f"ArrangeNodesAlias_{len(aliases)}"
                if name in aliases.values() or re.search(r"\b"+alias+r"\b",s):
                    raise ValueError("Ambiguous quoted tool name")
                aliases[alias]=name;edits.append((m.start()+len(child),m.end(2)+2,alias))
            sub=list(re.finditer(r"^"+re.escape(child+"\t")+r"Tools\s*=\s*(?:ordered\(\)\s*)?\{",s[a+1:b],re.M))
            if len(sub)>1:raise ValueError("Ambiguous nested Tools")
            if sub:
                i=a+sub[0].end()
                visit((i,pairs[i]),child+"\t")
    m=re.search(r"^\tTools\s*=\s*(?:ordered\(\)\s*)?\{",s,re.M)
    if not m:raise ValueError("Missing Tools")
    a=m.end()-1;visit((a,pairs[a]),"\t")
    for a,b,v in sorted(edits,reverse=True):s=s[:a]+v+s[b:]
    for alias,name in aliases.items():
        s=re.sub(r'SourceOp\s*=\s*"'+re.escape(name)+r'"','SourceOp = "'+alias+'"',s)
    return s,aliases


def plan_text(s):
    normal,aliases=normalize_for_plan(s)
    p=psd_layout.live_plan(normal)
    for row in p["rows"]:
        for key in ("name","parent"):row[key]=aliases.get(row[key],row[key])
        if any(ord(c)<32 or c=="|" for c in row["name"]+row["parent"]):
            raise ValueError("Unsupported tool name")
        if not all(math.isfinite(x) for x in row["old"]+row["new"]):
            raise ValueError("Nonfinite position")
    if len({r["name"] for r in p["rows"]})!=len(p["rows"]):
        raise ValueError("Ambiguous names")
    p["group_sizes"]={aliases.get(name,name):size for name,size in p.get("group_sizes",{}).items()}
    return p


def processing_text(s):
    """Normalize canvas positions only, retaining Underlay size and metadata."""
    pairs=psd_layout._brace_pairs(s)
    m=re.search(r"^\tTools\s*=\s*(?:ordered\(\)\s*)?\{",s,re.M)
    if not m:raise ValueError("Missing Tools")
    a=m.end()-1;s=s[a:pairs[a]+1]
    pat=re.compile(r'(ViewInfo\s*=\s*(?:OperatorInfo|GroupInfo|StickyNoteInfo|UnderlayInfo|PipeRouterInfo)\s*\{\s*Pos\s*=\s*\{)\s*'+psd_layout.NUMBER+r'\s*,\s*'+psd_layout.NUMBER+r'\s*\}')
    s=pat.sub(r'\1<POSITION>}',s)
    return re.sub(r"^\s*CtrlW(?:Zoom|Shown)\s*=\s*(?:true|false),?\s*$","",s,flags=re.M)


def copy_processing_text(s):
    """Separate export route: GroupInfo view geometry is display-only."""
    nodes,_=psd_layout.parse(s);pairs=psd_layout._brace_pairs(s)
    spans=[psd_layout.group_geometry(s,n,pairs)[1] for n in nodes.values() if n.reg=='GroupOperator']
    for a,b in sorted(spans,reverse=True):s=s[:a]+'<GROUP_VIEW>'+s[b:]
    return processing_text(s)


def export_resized_copy(initial,plan,work):
    out=psd_layout.resized_copy(initial,plan)
    if copy_processing_text(out)!=copy_processing_text(initial):
        raise ValueError('Expanded copy processing invariant mismatch')
    verified=plan_text(out)
    if verified['group_sizes'] or any(m['expanded_rectangle_overlaps'] for m in verified['scopes']):
        raise ValueError('Expanded copy layout did not fit')
    path=work/'Arrange Nodes - expanded groups.comp'
    path.write_text(out,encoding='utf8')
    return path


def lua_literal(s):
    return json.dumps(s,ensure_ascii=False)


LUA_APPLY=r"""
local f=assert(io.open(OUT,"w"))
local function w(...) local q={...};for i,v in ipairs(q)do q[i]=tostring(v)end;f:write(table.concat(q,"|").."\n");f:flush()end
local flow,before,ids=nil,{},{}
local undo,changed=false,0
local function apply()
  flow=assert(comp:GetViewList()["FlowView"],"Open current Fusion composition")
  for _,r in ipairs(rows)do
    local t=assert(comp:FindTool(r[1]),r[1].." missing")
    local a=t:GetAttrs();assert(a.TOOLS_RegID==r[3],r[1].." type changed")
    local x,y=flow:GetPos(t);assert(type(x)=="number" and type(y)=="number",r[1].." position invalid")
    before[r[1]]={x,y,t,x+(r[6]-r[4])/110,y+(r[7]-r[5])/33}
    ids[r[1]]=a.TOOLI_ID
    w("BASE",r[1],r[2],x,y)
  end
  comp:StartUndo("Arrange Nodes");undo=true
  -- Move existing annotation objects first; never create/replace or resize.
  for _,kind in ipairs({true,false})do
    for _,r in ipairs(rows)do
      if (r[3]=="Underlay")==kind then
        local b=before[r[1]]
        if math.abs(b[4]-b[1])>.001 or math.abs(b[5]-b[2])>.001 then
          changed=changed+1
          assert(flow:SetPos(b[3],b[4],b[5])~=false,r[1].." SetPos rejected")
        end
      end
    end
  end
  local used={}
  for _,r in ipairs(rows)do
    local b=before[r[1]];local x,y=flow:GetPos(b[3])
    assert(b[3]:GetAttrs().TOOLI_ID==ids[r[1]],r[1].." tool identity changed")
    assert(type(x)=="number" and type(y)=="number",r[1].." readback missing")
    assert(math.abs(x-b[4])<=1.35 and math.abs(y-b[5])<=1.35,r[1].." position readback differs")
    if r[3]~="Underlay" then
      local group=used[r[2]] or {};used[r[2]]=group
      local k=string.format("%.4f,%.4f",x,y)
      assert(not group[k],r[1].." overlapping node");group[k]=true
    end
    w("POS",r[1],r[2],b[1],b[2],x,y,b[4],b[5])
  end
end
local ok,why=pcall(apply)
if not ok and changed>0 then
  local rb,e=pcall(function()
    for _,r in ipairs(rows)do local b=before[r[1]];if b then assert(flow:SetPos(b[3],b[1],b[2])~=false)end end
    for _,r in ipairs(rows)do local b=before[r[1]];if b then local x,y=flow:GetPos(b[3]);assert(math.abs(x-b[1])<=.01 and math.abs(y-b[2])<=.01,r[1].." rollback")end end
  end)
  w("ROLLBACK",rb,e or "")
end
if undo then comp:EndUndo(ok and changed>0) end
w("OK",ok,why or "");f:close()
"""


def build_lua(plan,receipt):
    body=[]
    for r in plan["rows"]:
        body.append("{"+",".join([lua_literal(r["name"]),lua_literal(r["parent"]),lua_literal(r["reg"])]+list(map(str,r["old"]+r["new"])))+"},")
    return "local OUT="+lua_literal(str(receipt))+"\nlocal rows={\n"+"\n".join(body)+"\n}\n"+LUA_APPLY


def parse_receipt(lines,plan):
    if not lines or not lines[-1].startswith("OK|true|"):
        raise RuntimeError("Host layout failed: "+(lines[-1] if lines else "no result"))
    old={};new={}
    for line in lines[:-1]:
        a=line.split("|")
        if a[0]=="BASE" and len(a)==5:old[a[1]]=tuple(map(float,a[3:]))
        elif a[0]=="POS" and len(a)==9:new[a[1]]=tuple(map(float,a[5:7]))
        else:raise ValueError("Unexpected host result")
    names={r["name"] for r in plan["rows"]}
    if set(old)!=names or set(new)!=names:raise ValueError("Incomplete host readback")
    return old,new


def run(g,log_path=None):
    target=active_target(g);key=identity(target);_,p,t,item,index,c=target
    work=Path(tempfile.mkdtemp(prefix="Arrange-Nodes-"))
    pre=work/"before.comp";post=work/"after.comp";receipt=work/"host.txt";script=work/"apply.lua"
    if not item.ExportFusionComp(str(pre),index):raise RuntimeError("Cannot export current comp")
    initial=pre.read_text("utf8")
    plan=plan_text(initial);digest=processing_text(initial)
    if plan.get('group_sizes'):
        # There is no supported live GroupInfo resize in Resolve. A separate
        # .comp is intentionally generated, leaving the current composition
        # and Undo history untouched. Never report an in-place success.
        path=export_resized_copy(initial,plan,work)
        result=dict(status='ARRANGED_COPY',nodes=len(plan['rows']),moved=0,
            copy_path=str(path),resized_groups=len(plan['group_sizes']),position_only=True,
            processing_sha256=hashlib.sha256(copy_processing_text(initial).encode()).hexdigest(),
            scopes=plan['scopes'])
        if log_path:
            log_path=Path(log_path);log_path.parent.mkdir(parents=True,exist_ok=True)
            log_path.write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding='utf8')
        # The source export is reproducible and need not consume additional space.
        pre.unlink()
        return result
    if identity(active_target(g))!=key:raise RuntimeError("Current composition changed")
    script.write_text(build_lua(plan,receipt),encoding="utf8")
    c.ExecuteFile(str(script))
    for _ in range(300):
        if receipt.is_file():
            lines=receipt.read_text("utf8").splitlines()
            if lines and lines[-1].startswith("OK|"):break
        time.sleep(.15)
    else:raise RuntimeError("Host result unavailable; do not replay. Evidence: "+str(work))
    old,new=parse_receipt(lines,plan)
    if identity(active_target(g))!=key:raise RuntimeError("Composition switched; see "+str(work))
    if not item.ExportFusionComp(str(post),index):raise RuntimeError("Post-export missing: "+str(work))
    if processing_text(post.read_text("utf8"))!=digest:
        # Layout writes were one transaction; revert in the exact same comp.
        if identity(active_target(g))==key:c.Undo()
        raise RuntimeError("Processing invariant mismatch; Undo requested. Evidence: "+str(work))
    count=sum(old[k]!=new[k] for k in old)
    result=dict(status="PASS",nodes=len(plan["rows"]),moved=count,
        underlays=sum(r["reg"]=="Underlay" for r in plan["rows"]),
        before_wire=sum(m["before"] for m in plan["scopes"]),
        after_wire=sum(m["after"] for m in plan["scopes"]),
        processing_sha256=hashlib.sha256(digest.encode()).hexdigest(),position_only=True,
        scopes=plan["scopes"])
    if log_path:
        log_path=Path(log_path);log_path.parent.mkdir(parents=True,exist_ok=True)
        log_path.write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding="utf8")
    for file in (pre,post,receipt,script):file.unlink()
    work.rmdir()
    return result
