"""File index tests incl. large-dir perf. Run: python3 test_index.py"""
import os, sys, tempfile, time, unittest
HERE=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,HERE)
from core.index import FileIndex
class TestIndex(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.mkdtemp(prefix="index-")
        self.root=os.path.join(self.tmp,"root"); os.makedirs(self.root)
        self.idx=FileIndex(os.path.join(self.tmp,"idx.db"))
    def _make(self,rel,content="x"):
        p=os.path.join(self.root,rel); os.makedirs(os.path.dirname(p),exist_ok=True)
        open(p,"w").write(content); return p
    def test_search_incremental_prune(self):
        self._make("报告-2026.md"); self._make("sub/notes.py")
        r=self.idx.refresh([self.root]); self.assertEqual(r["indexed"],2)
        self.assertEqual(len(self.idx.search("报告")),1)
        self.assertEqual(len(self.idx.search("NOTES")),1)
        self._make("报告-新.md")
        r=self.idx.refresh([self.root]); self.assertEqual(r["updated"],1)
        os.remove(os.path.join(self.root,"sub/notes.py"))
        r=self.idx.refresh([self.root]); self.assertEqual(r["removed"],1)
        self.assertEqual(self.idx.search("notes"),[])
    def test_search_filtered_by_current_roots_and_protected(self):
        other = os.path.join(self.tmp, "other"); os.makedirs(other)
        open(os.path.join(other, "secret-note.txt"), "w").write("x")
        self._make("note.txt"); self._make("agent-key.txt")
        self.idx.refresh([self.root, other])
        # whitelist shrunk to root only: old other/ path must vanish,
        # agent-key.txt inside the root must never be returned.
        hits = self.idx.search("note", roots=[self.root],
                               protected=[os.path.join(self.root,
                                                       "agent-key.txt")])
        self.assertEqual([h["name"] for h in hits], ["note.txt"])
        self.assertEqual(self.idx.search("agent-key", roots=[self.root]), [])
        self.assertEqual(self.idx.search("secret", roots=[self.root]), [])

    def test_protected_dir_pruned_and_secret_basenames(self):
        prot = os.path.join(self.root, "protected")
        os.makedirs(prot)
        open(os.path.join(prot, "secret-note.txt"), "w").write("x")
        self._make("note.txt"); self._make("agent-tasks.json")
        self._make("cert.pem")
        self.idx.refresh([self.root], protected_dirs=[prot])
        self.assertEqual(self.idx.search("secret"), [])
        self.assertEqual(self.idx.search("agent-tasks"), [])
        self.assertEqual(self.idx.search("cert"), [])
        self.assertEqual([h["name"] for h in self.idx.search("note")],
                         ["note.txt"])

    def test_symlink_dir_not_indexed(self):
        other = os.path.join(self.tmp, "other"); os.makedirs(other)
        open(os.path.join(other, "linked-note.txt"), "w").write("x")
        try:
            os.symlink(other, os.path.join(self.root, "linkdir"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        self._make("note.txt")
        self.idx.refresh([self.root])
        self.assertEqual(self.idx.search("linked"), [])

    def test_large_dir_perf(self):
        for d in range(50):
            for f in range(100):
                self._make(f"dir{d}/file-{f}.txt")
        t0=time.time(); r=self.idx.refresh([self.root])
        build=time.time()-t0
        t0=time.time(); hits=self.idx.search("file-42")
        search=time.time()-t0
        print(f"5000 files: build {build:.2f}s search {search*1000:.1f}ms hits {len(hits)}")
        self.assertEqual(r["indexed"],5000)
        self.assertLess(search,1.0)
if __name__=="__main__": unittest.main(verbosity=2)
