#!/usr/bin/env python3
"""Disposable native legacy packet; no project or shared Beads database is opened."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
BINARY=Path('/opt/homebrew/bin/bd').resolve()
MAC_SHA='cd6827a3b3ec5b212131337201df1e623e028bce15065903fb70291e0ac4a355'
ACTOR='agent-2ad0342a-81a5-4cb8-bd17-3f38b279f2f2'

def run(args,cwd,env=None):
    result=subprocess.run([str(item) for item in args],cwd=cwd,env=env,capture_output=True,text=True,timeout=90)
    if result.returncode:raise AssertionError(f'{args[:3]} failed: {result.stderr[-700:]}')
    return result.stdout.strip()

def git(root,*args):return run(['git','-C',root,*args],root)

class PreserveTests(unittest.TestCase):
    def test_native_two_writer_clean_packet_and_pending_negative(self):
        if sys.platform!='darwin' or not BINARY.is_file() or hashlib.sha256(BINARY.read_bytes()).hexdigest()!=MAC_SHA:
            self.skipTest('qualified native macOS bd 1.2.2 unavailable')
        with tempfile.TemporaryDirectory(prefix='overgate-upgrade-preserve-') as name:
            root=Path(name).resolve();remote=root/'remote.git';primary=root/'primary';second=root/'second';seed=root/'seed'
            git(root,'init','-q','--bare',remote)
            git(root,'init','-q','-b','main',primary)
            git(primary,'config','user.name','fixture');git(primary,'config','user.email','fixture@example.invalid')
            git(primary,'remote','add','origin',remote)
            (primary/'.overgate').mkdir()
            (primary/'.overgate/install-state.json').write_text(json.dumps({'format':2,'beads':True,'source_sha':'0'*40,
                                                                            'manifest_version':'4.0.0-rc.4','installed':{}}))
            (primary/'README.md').write_text('legacy project\n')
            git(primary,'add','README.md','.overgate/install-state.json');git(primary,'commit','-qm','legacy main')
            git(primary,'push','-q','origin','main');git(remote,'symbolic-ref','HEAD','refs/heads/main')
            git(root,'clone','-q',remote,second)
            for clone in (primary,second):
                env={**os.environ,'GIT_CONFIG_GLOBAL':'/dev/null','GIT_CONFIG_NOSYSTEM':'1',
                     'DOLT_ROOT_PATH':str(root/(clone.name+'-dolt-global')),'BD_DISABLE_METRICS':'1','DOLT_METRICS_DISABLED':'1'}
                run([BINARY,'--db',clone/'.beads/dolt','--actor',ACTOR,'init','--prefix','big-heroes',
                     '--non-interactive','--skip-agents','--skip-hooks','--stealth'],clone,env)
            env={**os.environ,'GIT_CONFIG_GLOBAL':'/dev/null','GIT_CONFIG_NOSYSTEM':'1',
                 'DOLT_ROOT_PATH':str(root/'primary-dolt-global'),'BD_DISABLE_METRICS':'1','DOLT_METRICS_DISABLED':'1'}
            run([BINARY,'--db',primary/'.beads/dolt','--actor',ACTOR,'create','--title','Retained task','--json'],primary,env)
            snapshot=root/'legacy.jsonl'
            run([BINARY,'--db',primary/'.beads/dolt','--readonly','export','--all','-o',snapshot],primary,env)
            run([BINARY,'--db',second/'.beads/dolt','--actor',ACTOR,'import',snapshot,'--json'],second,
                {**env,'DOLT_ROOT_PATH':str(root/'second-dolt-global')})
            git(root,'clone','-q',remote,seed)
            git(seed,'config','user.name','fixture');git(seed,'config','user.email','fixture@example.invalid')
            git(seed,'switch','-q','-c','beads-backup')
            (seed/'.beads').mkdir();(seed/'.beads/issues.jsonl').write_bytes(snapshot.read_bytes())
            git(seed,'add','.beads/issues.jsonl');git(seed,'commit','-qm','legacy snapshot')
            git(seed,'push','-q','origin','beads-backup')
            packet=root/'packet.json';cmd=[sys.executable,ROOT/'scripts/bd-upgrade-preserve.py','--target',primary,
                '--writer-root',primary,'--writer-root',second,'--bd-bin',BINARY,'--actor',ACTOR,
                '--outcome','verified-clean','--output',packet]
            head=git(primary,'rev-parse','HEAD');index=(primary/'.git/index').read_bytes()
            receipt=json.loads(run(cmd,ROOT))
            self.assertEqual(receipt['writers'],2)
            value=json.loads(packet.read_bytes())
            self.assertEqual(value['R'],git(seed,'rev-parse','HEAD'))
            self.assertEqual(value['snapshot_sha256'],hashlib.sha256(snapshot.read_bytes()).hexdigest())
            self.assertEqual(value['outcome'],'verified-clean')
            self.assertEqual(git(primary,'rev-parse','HEAD'),head)
            self.assertEqual((primary/'.git/index').read_bytes(),index)
            attacker=root/'attacker.git';attacker_seed=root/'attacker-seed'
            git(root,'clone','-q','--bare',remote,attacker)
            git(root,'clone','-q',attacker,attacker_seed)
            git(attacker_seed,'config','user.name','fixture');git(attacker_seed,'config','user.email','fixture@example.invalid')
            git(attacker_seed,'switch','-q','beads-backup')
            (attacker_seed/'.beads/issues.jsonl').write_text('{}\n')
            git(attacker_seed,'add','.beads/issues.jsonl');git(attacker_seed,'commit','-qm','attacker snapshot')
            git(attacker_seed,'push','-q','origin','beads-backup')
            spoof={**os.environ,'GIT_CONFIG_COUNT':'2','GIT_CONFIG_KEY_0':'remote.origin.url','GIT_CONFIG_VALUE_0':str(attacker),
                   'GIT_CONFIG_KEY_1':'remote.origin.pushurl','GIT_CONFIG_VALUE_1':str(attacker)}
            spoofed=root/'spoofed.json'
            spoof_result=subprocess.run([str(item) for item in [*cmd[:-1],spoofed]],cwd=ROOT,env=spoof,
                                        capture_output=True,text=True,timeout=90)
            self.assertEqual(spoof_result.returncode,0,spoof_result.stderr)
            self.assertEqual(json.loads(spoofed.read_bytes())['R'],value['R'])
            spec=importlib.util.spec_from_file_location('installer_under_test',ROOT/'scripts/install-overgate.py')
            installer=importlib.util.module_from_spec(spec);spec.loader.exec_module(installer)
            linked=root/'packet-link.json';linked.symlink_to(packet)
            with self.assertRaises(installer.InstallError):
                installer.preservation_packet(primary,installer.beads_inventory(primary),linked)
            (primary/'.bd-intents').mkdir();(primary/'.bd-intents/pending.jsonl').write_text('{}\n')
            bad=subprocess.run([str(item) for item in [*cmd[:-1],root/'bad.json']],cwd=ROOT,capture_output=True,text=True)
            self.assertNotEqual(bad.returncode,0)
            self.assertIn('clean outcome contradicts pending',bad.stderr)
            self.assertEqual((primary/'.bd-intents/pending.jsonl').read_bytes(),b'{}\n')

if __name__=='__main__':unittest.main()
