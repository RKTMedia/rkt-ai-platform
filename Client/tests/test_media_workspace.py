import tempfile,unittest
from rkt_client.media_workspace import make_params
class MediaForm(unittest.TestCase):
    def test_chat_accepts_and_queues_more_than_eight_attachments(self):
        import json
        from pathlib import Path
        from rkt_client.store import Store
        from rkt_client.ux_store import UXStore
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);workspace=root/'workspace';workspace.mkdir();database=root/'database';database.mkdir()
            store=Store(database/'workspace.sqlite3')
            try:
                space=store.create_space('Test',workspace,'Test')
                chat=store.create_chat(space['id'],'Batch','professional','workspace',32768)
                files=[]
                for index in range(10):
                    path=root/(f'image-{index}.mov' if index==9 else f'image-{index}.png');path.write_bytes(b'png');files.append(path)
                attached=store.attach(chat['id'],files)
                self.assertEqual(len(attached),10)
                queued=UXStore(store).enqueue(chat['id'],'Edit each image separately',attached)
                row=store.db.execute('SELECT data FROM ui_queue WHERE id=?',(queued,)).fetchone()
                self.assertEqual(len(json.loads(row[0])['files']),10)
            finally:store.close()
    def test_previous_media_reference_resolves_ordinal_and_edit_context(self):
        from pathlib import Path
        from rkt_client.portable import previous_media_reference
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);first=root/'first.png';second=root/'second.png';generated=root/'generated.png';variant=root/'variant-2.png'
            for path in (first,second,generated,variant):path.write_bytes(b'image')
            messages=[{'role':'user','attachments':[str(first),str(second)]}]
            jobs=[{'files':[str(generated),str(variant)]}]
            resolve=lambda value:Path(value)
            self.assertEqual(previous_media_reference('изменить первое фото',messages,jobs,resolve,'image'),first)
            self.assertEqual(previous_media_reference('Сделай фон светлее',messages,jobs,resolve,'image'),variant)
            self.assertEqual(previous_media_reference('верни второй вариант',messages,jobs,resolve,'image'),variant)
            self.assertIsNone(previous_media_reference('создай новую картинку',messages,jobs,resolve,'image'))
    def test_batch_continues_after_one_failed_image(self):
        import json
        from rkt_client.portable import PortableTools
        tools=PortableTools.__new__(PortableTools);events=[];tools.emit=lambda *args,**kwargs:events.append((args,kwargs))
        results=['{"files":["one.png"]}',RuntimeError('failed'),' {"files":["three.png"]}']
        def media(name,args):
            value=results.pop(0)
            if isinstance(value,Exception):raise value
            return value
        tools.media=media
        value=json.loads(tools.media_batch({'prompt':'same edit','references':['1.png','2.png','3.png']}))
        self.assertEqual(value['count'],3);self.assertEqual(value['completed'],['one.png','three.png'])
        self.assertEqual(len(value['failed']),1);self.assertTrue(value['partial']);self.assertEqual(len(results),0)
    def test_batch_and_reference(self):
        p=make_params('image_edit','one\ntwo',True,True,'file',width='512',height='512',seed='3');self.assertEqual(p['prompts'],['one','two']);self.assertEqual(p['reference'],'file');self.assertEqual(p['seed'],3)
    def test_ffmpeg_params_and_missing_reference(self):
        self.assertEqual(make_params('video_trim','',False,False,'file',start='1.5',duration='4')['duration'],4);self.assertRaises(ValueError,make_params,'image_edit','hello',False,True)
    def test_voice_instruct(self):
        self.assertEqual(make_params('speech','hello',False,False,voice='calm')['voice'],'calm')
    def test_large_upload_client(self):
        from rkt_client.media_workspace import upload
        import tempfile,base64,hashlib
        from pathlib import Path
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'clip.mp4';data=b'a'*(11*1024*1024);p.write_bytes(data);received=bytearray();api=Mock()
            def call(path,body=None,*args,**kwargs):
                if path.endswith('capabilities'):return {'media_chunk_upload':True,'media_upload_mib':256}
                if path.endswith('begin'):self.assertEqual(body['sha256'],hashlib.sha256(data).hexdigest());return {'offset':0}
                if path.endswith('chunk'):self.assertEqual(body['offset'],len(received));received.extend(base64.b64decode(body['data']));return {'offset':len(received)}
                if path.endswith('finish'):return {'id':body['id']}
                raise AssertionError(path)
            api.call.side_effect=call;self.assertEqual(len(upload(api,p)),32);self.assertEqual(received,data)
