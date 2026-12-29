"""The run's SQLite stores: transport records and the controller's documents, with old runs' files still read."""
import json
from pathlib import Path
import tempfile
import unittest

from eb_ai.storage import session_store
from eb_ai.storage.receipt import atomic_json


class DocumentStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup);self.addCleanup(session_store._REGISTERED.clear)

    def test_records_go_into_the_store_schemas_stay_files_and_readers_find_both(self):
        controller=self.root/'run'/'campaign-controller'
        store=session_store.register(controller)
        turn=controller/'faction-3'/'turn-1-4';turn.mkdir(parents=True)
        atomic_json(turn/'turn.json',{'phase':'orders-completed','context':{'turn':1}})
        atomic_json(turn/'model'/'plan.schema.json',{'type':'object'})
        self.assertFalse((turn/'turn.json').exists());self.assertTrue((turn/'model'/'plan.schema.json').exists())
        self.assertEqual(session_store.read_document(turn/'turn.json')['phase'],'orders-completed')
        sink=session_store.LineSink(store,turn/'phase-spans.jsonl')
        sink.write(json.dumps({'event':'finished','phase':'catalog','seconds':1.5})+'\n')
        store.close();session_store._REGISTERED.clear()
        # Another process (no registered store): found by walking up from the path, or by glob from the run.
        self.assertEqual(session_store.read_document(turn/'turn.json')['context'],{'turn':1})
        self.assertEqual(session_store.read_lines(turn/'phase-spans.jsonl')[0]['phase'],'catalog')
        found=session_store.glob_documents(self.root,'*/campaign-controller/faction-*/turn-*/turn.json')
        self.assertEqual([p.name for p,_ in found],['turn.json'])

    def test_old_runs_files_are_still_read(self):
        old=self.root/'old'/'campaign-controller'/'faction-0'/'turn-0-0';old.mkdir(parents=True)
        (old/'turn.json').write_text(json.dumps({'phase':'orders-completed'}))
        (old/'phase-spans.jsonl').write_text(json.dumps({'event':'started'})+'\n')
        self.assertEqual(session_store.read_document(old/'turn.json'),{'phase':'orders-completed'})
        self.assertEqual(session_store.read_lines(old/'phase-spans.jsonl'),[{'event':'started'}])
        self.assertEqual(len(session_store.glob_documents(self.root/'old'/'campaign-controller','faction-*/turn-*/turn.json')),1)
        self.assertIsNone(session_store.read_document(old/'missing.json'))


class ModelCallArchiveTests(unittest.TestCase):
    def test_a_finished_calls_files_become_one_record_and_the_folder_goes(self):
        with tempfile.TemporaryDirectory() as name:
            controller=Path(name)/'campaign-controller';session_store.register(controller)
            try:
                call=controller/'faction-1'/'turn-0-1'/'model'/'abc';call.mkdir(parents=True)
                (call/'instructions.txt').write_text('Rule.');(call/'campaign-report.json').write_text('{"turn":0}')
                atomic_json(call/'schema.json',{'type':'object'});(call/'schema.json').chmod(0o444)
                atomic_json(call/'receipt.json',{'phase':'validated'})
                session_store.archive_call(call)
                self.assertFalse(call.exists())
                files=session_store.call_files(call)
                self.assertEqual(files['instructions.txt'],'Rule.');self.assertIn('schema.json',files)
                self.assertEqual(session_store.read_document(call/'receipt.json'),{'phase':'validated'})
            finally:session_store._REGISTERED.clear()

    def test_calls_outside_a_store_keep_their_files(self):
        with tempfile.TemporaryDirectory() as name:
            call=Path(name)/'commander'/'abc';call.mkdir(parents=True);(call/'instructions.txt').write_text('x')
            session_store.archive_call(call)
            self.assertTrue((call/'instructions.txt').exists())


class TransportStoreTests(unittest.TestCase):
    def test_pending_order_survives_and_old_logs_are_read(self):
        with tempfile.TemporaryDirectory() as name:
            directory=Path(name)
            store=session_store.TransportStore(directory)
            store.pending({'request':'a','action':'move_character','faction':1,'turn':2,'serial':3},unit='u',invocation='i',sent_at=1.0)
            store.pending({'request':'b','action':'tax','faction':1,'turn':2,'serial':3},unit='u',invocation='i',sent_at=2.0)
            store.received('b',{'ok':True},received_at=2.5)
            store.stream('sent_at',1.0,{'request':'a'});store.timing({'request':'a','seconds':0.1});store.close()
            self.assertEqual([m['request'] for m in session_store.pending_requests(directory)],['a'])
            self.assertEqual([r for _,r in session_store.stream_records(directory)],[{'sent_at':1.0,'message':{'request':'a'}}])
            self.assertEqual(session_store.timing_records(directory),[{'request':'a','seconds':0.1}])
        with tempfile.TemporaryDirectory() as name:
            directory=Path(name)
            (directory/'native-stream.jsonl').write_text(json.dumps({'received_at':5,'message':{'type':'x'}})+'\n'+'{"partial')
            records=list(session_store.stream_records(directory))
            self.assertEqual(len(records),1)
            # A watcher resumes at the returned offset and sees nothing new until the tail is complete.
            self.assertEqual(list(session_store.stream_records(directory,records[-1][0])),[])

    def test_stream_records_tolerates_a_new_store_before_its_schema_exists(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as name:
            directory=Path(name)
            sqlite3.connect(directory/'transport.sqlite').close()
            self.assertEqual(list(session_store.stream_records(directory)),[])


if __name__=='__main__':unittest.main()
