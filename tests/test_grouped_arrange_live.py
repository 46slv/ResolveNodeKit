import unittest
from resolve_node_kit.fusion.arrange_live import plan_text, processing_text

GROUPED='''Composition {
\tTools = {
\t\tBackdrop = Background {
\t\t\tViewInfo = OperatorInfo { Pos = { 0, 0 } },
\t\t},
\t\tFolderGroup01 = GroupOperator {
\t\t\tOutputs = {
\t\t\t\tMainOutput1 = InstanceOutput { SourceOp = "MM01", Source = "Output", },
\t\t\t},
\t\t\tViewInfo = GroupInfo { Pos = { 330, -99 }, Size = { 800, 450, 400, 24.2424 }, Scale = 1, Offset = { 0, 0 } },
\t\t\tTools = {
\t\t\t\tCanvas = Background {
\t\t\t\t\tViewInfo = OperatorInfo { Pos = { -220, 180 } },
\t\t\t\t},
\t\t\t\tSource = Background {
\t\t\t\t\tViewInfo = OperatorInfo { Pos = { 150, 65 } },
\t\t\t\t},
\t\t\t\tMM01 = MultiMerge {
\t\t\t\t\tInputs = {
\t\t\t\t\t\tBackground = Input { SourceOp = "Canvas", Source = "Output", },
\t\t\t\t\t\t["Layer1.Foreground"] = Input { SourceOp = "Source", Source = "Output", },
\t\t\t\t\t},
\t\t\t\t\tViewInfo = OperatorInfo { Pos = { 150, 180 } },
\t\t\t\t},
\t\t\t},
\t\t},
\t\tSectionFolder01 = Merge {
\t\t\tInputs = {
\t\t\t\tBackground = Input { SourceOp = "Backdrop", Source = "Output", },
\t\t\t\tForeground = Input { SourceOp = "MM01", Source = "Output", },
\t\t\t},
\t\t\tViewInfo = OperatorInfo { Pos = { 330, 0 } },
\t\t},
\t\tMediaOut1 = Saver {
\t\t\tInputs = {
\t\t\t\tIndex = Input { Value = "0", },
\t\t\t\tInput = Input { SourceOp = "SectionFolder01", Source = "Output", },
\t\t\t},
\t\t\tViewInfo = OperatorInfo { Pos = { 550, 0 } },
\t\t},
\t},
}
'''
class GroupedArrangeTests(unittest.TestCase):
    def test_readable_generated_group_preserved(self):
        p=plan_text(GROUPED)
        self.assertTrue(any(x['old']!=x['new'] for x in p['rows'])) # prior collapsed-only rail overlapped expanded group
        self.assertTrue(all(not m['expanded_rectangle_overlaps'] for m in p['scopes']))
        self.assertFalse(p['group_sizes'])
        self.assertEqual(p['scopes'][0]['main_rail'],['Backdrop','SectionFolder01','MediaOut1'])
        self.assertEqual(p['scopes'][1]['main_rail'],['Canvas','MM01'])
    def test_disordered_group_keeps_nodes_within_its_actual_view(self):
        bad=GROUPED.replace('Pos = { 150, 65 }','Pos = { -220, 180 }')
        p=plan_text(bad)
        children=[x for x in p['rows'] if x['parent']=='FolderGroup01']
        self.assertTrue(any(x['old']!=x['new'] for x in children))
        self.assertEqual(len({tuple(x['new']) for x in children}),len(children))
        self.assertTrue(all(abs(x['new'][0])<=345 and 33<=x['new'][1]<=417 for x in children))
        self.assertNotEqual(processing_text(GROUPED),processing_text(GROUPED.replace('Size = { 800, 450','Size = { 810, 450')))

    def test_old_small_group_yields_separate_processing_identical_copy(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from resolve_node_kit.fusion.arrange_live import export_resized_copy, copy_processing_text
        tiny=GROUPED.replace('Size = { 800, 450, 400, 24.2424 }','Size = { 200, 120, 100, 24.2424 }')
        plan=plan_text(tiny)
        self.assertTrue(plan['group_sizes'])
        with TemporaryDirectory() as d:
            path=export_resized_copy(tiny,plan,Path(d));new=path.read_text('utf8')
            self.assertEqual(copy_processing_text(tiny),copy_processing_text(new))
            revised=plan_text(new)
            self.assertFalse(revised['group_sizes'])
            self.assertFalse(any(m['expanded_rectangle_overlaps'] for m in revised['scopes']))
