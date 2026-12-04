import os
import hashlib
from pathlib import Path
import sys
import tempfile
import subprocess
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_runtime
import prepare_runtime
import qa_paths
from qa_paths import ROOT, evidence_path, new_evidence_path, release_generated_inputs


class QaPathsTest(unittest.TestCase):
    def test_reject_checkout_and_protected_subtrees_before_creating(self):
        for path in (ROOT, ROOT / '.shop/qa', ROOT / '.runtime/qa', ROOT / 'shared-files/qa', ROOT / 'target/qa'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                evidence_path(path)

    def test_output_location_is_stable_and_not_created(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {'PBL4_RESULTS_DIR': temporary}):
            first = new_evidence_path('store'); second = new_evidence_path('store')
            self.assertEqual(first, second)
            self.assertEqual(first, Path(temporary).resolve() / 'store')
            self.assertFalse(first.exists())

    def test_default_outputs_only_use_ignored_result_directories(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(new_evidence_path('store'), ROOT / 'target/test-results/latest/store')
        for path in (ROOT / 'target/test-results/store', ROOT / 'target/benchmark-results'):
            self.assertEqual(evidence_path(path), path)

    def test_bad_results_roots_and_labels_fail_closed(self):
        for parent in ('relative', str(ROOT / 'target')):
            with patch.dict(os.environ, {'PBL4_RESULTS_DIR': parent}), self.assertRaises(ValueError):
                new_evidence_path('store')
        with self.assertRaises(ValueError):
            new_evidence_path('../outside')

    def test_existing_benchmark_output_survives_failed_cli(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary); output=root/'existing';output.mkdir()
            marker=output/'user-data';marker.write_bytes(b'preserve')
            env=root/'private.env'
            env.write_text('STORE_ENV=test\nSHOP_DB_URL=jdbc:postgresql://127.0.0.1:9/postgres\nSHOP_DB_USER=test\nSHOP_DB_PASSWORD=fixture\nSHOP_FILES_DIR='+str(root/'files')+'\n',encoding='utf-8')
            result=subprocess.run([sys.executable,'-B',str(ROOT/'scripts/benchmark/store_runner.py'),'--env-file',str(env),'--out',str(output)],capture_output=True,timeout=15)
            self.assertNotEqual(result.returncode,0)
            self.assertEqual(marker.read_bytes(),b'preserve')
            self.assertEqual([p.name for p in output.iterdir()],['user-data'])

    def test_broken_directory_link_is_rejected_before_resolution(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);link=root/'link';missing=root/'missing'
            if os.name=='nt':
                result=subprocess.run(['cmd','/c','mklink','/J',str(link),str(missing)],capture_output=True)
                if result.returncode:self.skipTest('Directory junction unavailable')
            else:link.symlink_to(missing,target_is_directory=True)
            with self.assertRaises(ValueError):evidence_path(link/'output')
            self.assertFalse(missing.exists())

    def test_release_keeps_other_data_and_writes_hash_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/'input.bin').write_bytes(b'abc');(root/'database').write_bytes(b'preserve')
            result=release_generated_inputs(root,{'input.bin':{'bytes':3,'sha256':hashlib.sha256(b'abc').hexdigest()}},'test fixture recipe')
            self.assertFalse((root/'input.bin').exists())
            self.assertEqual((root/'database').read_bytes(),b'preserve')
            self.assertEqual(result['removed_logical_bytes'],3)
            self.assertTrue((root/'fixture-inputs.json').exists())

    def test_release_validates_all_hashes_before_any_deletion(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            for name in ('first','second'):(root/name).write_bytes(b'abc')
            artifacts={'first':{'bytes':3,'sha256':hashlib.sha256(b'abc').hexdigest()},'second':{'bytes':3,'sha256':'0'*64}}
            with self.assertRaises(ValueError):release_generated_inputs(root,artifacts,'recipe')
            self.assertTrue((root/'first').exists() and (root/'second').exists())

    def test_release_rejects_escape_before_touching_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            with self.assertRaises(ValueError):
                release_generated_inputs(root,{'../outside':{'bytes':0,'sha256':'0'*64}},'recipe')

    def run_output_tool(self, root, code, *, wait=False):
        script = ('import sys, os\nfrom pathlib import Path\n'
                  'sys.path.insert(0,sys.argv[1])\nimport qa_paths\n'
                  'qa_paths.ROOT=Path(sys.argv[2]).resolve()\n' + code)
        env = {k:v for k,v in os.environ.items() if k != 'PBL4_RESULTS_DIR'}
        command = [sys.executable, '-B', '-c', script, str(ROOT/'scripts'), str(root)]
        if wait:
            return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        return subprocess.run(command, capture_output=True, text=True, timeout=15, env=env)

    def test_default_repeat_replaces_only_latest_and_preserves_retained_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            historical=root/'target/benchmark-results/results.json'
            historical.parent.mkdir(parents=True);historical.write_bytes(b'retained benchmark')
            for value in ('first', 'second'):
                result=self.run_output_tool(root,"p=qa_paths.prepare_results(None,'store')\np.mkdir()\n(p/'result.json').write_text("+repr(value)+")\n")
                self.assertEqual(result.returncode,0,result.stderr)
            current=root/'target/test-results/latest/store'
            self.assertEqual((current/'result.json').read_text(),'second')
            self.assertEqual([p.name for p in current.iterdir()],['result.json'])
            self.assertEqual(historical.read_bytes(),b'retained benchmark')

    def test_concurrent_default_run_cannot_remove_active_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            child=self.run_output_tool(root,"p=qa_paths.prepare_results(None,'store')\np.mkdir()\n(p/'active').write_text('keep')\nprint('ready',flush=True)\nsys.stdin.read(1)\n",wait=True)
            try:
                self.assertEqual(child.stdout.readline().strip(),'ready')
                other=self.run_output_tool(root,"qa_paths.prepare_results(None,'store')\n")
                self.assertNotEqual(other.returncode,0)
                self.assertEqual((root/'target/test-results/latest/store/active').read_text(),'keep')
            finally:
                child.communicate('x',timeout=10)

    def test_linked_previous_result_refuses_cleanup_without_partial_deletion(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);current=root/'target/test-results/latest/store'
            current.mkdir(parents=True);(current/'first').write_bytes(b'keep')
            external=root/'external';external.mkdir();(external/'user-data').write_bytes(b'outside')
            link=current/'linked'
            if os.name=='nt':
                linked=subprocess.run(['cmd','/c','mklink','/J',str(link),str(external)],capture_output=True)
                if linked.returncode:self.skipTest('Directory junction unavailable')
            else:link.symlink_to(external,target_is_directory=True)
            result=self.run_output_tool(root,"qa_paths.prepare_results(None,'store')\n")
            self.assertNotEqual(result.returncode,0)
            self.assertEqual((current/'first').read_bytes(),b'keep')
            self.assertEqual((external/'user-data').read_bytes(),b'outside')

    def test_explicit_result_path_is_never_cleared(self):
        with tempfile.TemporaryDirectory() as temporary:
            existing=Path(temporary)/'saved';existing.mkdir();(existing/'data').write_bytes(b'keep')
            self.assertEqual(qa_paths.prepare_results(existing,'store'),existing.resolve())
            with self.assertRaises(FileExistsError):existing.mkdir()
            self.assertEqual((existing/'data').read_bytes(),b'keep')

    def test_benchmark_latest_is_separate_from_test_latest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            code="a=qa_paths.prepare_results(None,'store')\nb=qa_paths.prepare_results(None,'store',benchmark=True)\nassert a==qa_paths.ROOT/'target/test-results/latest/store'\nassert b==qa_paths.ROOT/'target/benchmark-results/latest/store'\n"
            result=self.run_output_tool(root,code)
            self.assertEqual(result.returncode,0,result.stderr)


if __name__ == '__main__':
    unittest.main()
