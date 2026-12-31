import unittest
from resolve_node_kit.fusion.arrange_live import plan_text, processing_text, build_lua

# Real Resolve export grammar: MediaOut appears as Saver with Index.
COMP='''Composition {
\tTools = {
\t\tBackground00 = Background {
\t\t\tViewInfo = OperatorInfo { Pos = { 0, 0 } },
\t\t},
\t\tSource = Background {
\t\t\tViewInfo = OperatorInfo { Pos = { 330, -99 } },
\t\t},
\t\tMM = MultiMerge {
\t\t\tInputs = {
\t\t\t\tBackground = Input { SourceOp = "Background00", Source = "Output", },
\t\t\t\t["Layer1.Foreground"] = Input { SourceOp = "Source", Source = "Output", },
\t\t\t},
\t\t\tViewInfo = OperatorInfo { Pos = { 550, 0 } },
\t\t},
\t\tFolder = Underlay {
\t\t\tInputs = {
\t\t\t\tComments = Input { Value = "PSD folder: sample", },
\t\t\t},
\t\t\tViewInfo = UnderlayInfo {
\t\t\t\tPos = { 450, -130 },
\t\t\t\tSize = { 420, 300 }
\t\t\t},
\t\t},
\t\tMediaOut1 = Saver {
\t\t\tInputs = {
\t\t\t\tIndex = Input { Value = "0", },
\t\t\t\tInput = Input { SourceOp = "MM", Source = "Output", },
\t\t\t},
\t\t\tViewInfo = OperatorInfo { Pos = { 770, 0 } },
\t\t},
\t\tMediaOut2 = Saver {
\t\t\tInputs = {
\t\t\t\tIndex = Input { Value = "1", },
\t\t\t},
\t\t\tViewInfo = OperatorInfo { Pos = { 990, -220 } },
\t\t},
\t},
}
'''

class LiveLayoutTests(unittest.TestCase):
    def test_primary_connected_output_and_fixed_underlay(self):
        p=plan_text(COMP)
        rows={r["name"]:r for r in p["rows"]}
        self.assertEqual(len(rows),6)
        self.assertEqual(rows["MediaOut1"]["reg"],"MediaOut")
        self.assertEqual(p["scopes"][0]["main_rail"],["Background00","MM","MediaOut1"])
        self.assertTrue(p["scopes"][0]["rail_same_y"])
        folder=rows["Folder"]
        self.assertEqual(folder["size"],[420,300])
        x,y=folder["new"];width,height=folder["size"]
        for name in ("Source","MM"):
            px,py=rows[name]["new"]
            self.assertLessEqual(x-width/2,px)
            self.assertLessEqual(px,x+width/2)
            self.assertLessEqual(y,py)
            self.assertLessEqual(py,y+height)
        self.assertEqual(len({tuple(v["new"]) for v in rows.values() if v["reg"]!="Underlay"}),5)
        self.assertIn('comp:StartUndo("Arrange Nodes")',build_lua(p,"receipt.txt"))
        self.assertNotIn("DeleteTool",build_lua(p,"receipt.txt"))
    def test_existing_good_rail_can_keep_nodes_and_fix_box_top(self):
        from types import SimpleNamespace
        from resolve_node_kit.fusion.psd_layout import _preserve_if_readable
        nodes={n:SimpleNamespace(old=xy) for n,xy in
               {"root":(0,0),"branch":(260,-80),"merge":(260,0),"out":(500,0)}.items()}
        boxes=[dict(left=150,right=370,y=0,h=180,psd_folder=True)]
        fixed=_preserve_if_readable(nodes,list(nodes),boxes,["root","merge","out"])
        self.assertEqual(fixed,{0:(260,-100)})
    def test_processing_normalization_preserves_underlay_size_and_inputs(self):
        self.assertEqual(processing_text(COMP),processing_text(COMP.replace("Pos = { 450, -130 }","Pos = { 500, -200 }")))
        self.assertNotEqual(processing_text(COMP),processing_text(COMP.replace("Size = { 420, 300 }","Size = { 421, 300 }")))
        self.assertNotEqual(processing_text(COMP),processing_text(COMP.replace('SourceOp = "MM"','SourceOp = "Source"')))
if __name__=="__main__":unittest.main()
