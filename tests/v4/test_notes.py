from pathlib import Path
import sys,tempfile,unittest
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'python'))
from qatlib_metadata.notes import source_docstring,backfill_source_docstrings
from qatlib_metadata.common import digest_bytes

class NoteTests(unittest.TestCase):
    def row(self,fqn='Qatlib.foo'):
        return {'fqn':fqn,'file':'Qatlib/Foo.lean','range':{'start':{'line':1}},
                'selection_range':{'start':{'line':3,'char_utf16':8},'end':{'line':3,'char_utf16':11}}}
    def test_exact_docstring_nested_comment_and_generated_range(self):
        source='/-- A theorem /- nested -/\nwith a note. -/\ntheorem foo : True := by trivial\n'
        self.assertEqual(source_docstring(self.row(),source),'A theorem /- nested -/\nwith a note.')
        self.assertIsNone(source_docstring(self.row('Qatlib.generated'),source))
    def test_backfill_requires_source_sha(self):
        source='/-- Description\nhere. -/\ntheorem foo : True := by trivial\n'
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'Qatlib/Foo.lean';p.parent.mkdir();p.write_text(source)
            row=self.row();row['source_sha256']=digest_bytes(p.read_bytes())
            self.assertEqual(backfill_source_docstrings(root,[row]),({'Qatlib.foo':'Description\nhere.'},[]))
            row['source_sha256']='0'*64
            with self.assertRaisesRegex(ValueError,'digest mismatch'):
                backfill_source_docstrings(root,[row])
