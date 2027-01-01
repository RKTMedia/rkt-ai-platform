import unittest
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rkt_agent.tools import Tools


class ChatMediaSelectionTests(unittest.TestCase):
    def test_assistant_exposes_only_selected_image_tools_in_readonly_chat(self):
        tools=Tools.__new__(Tools)
        tools.s=SimpleNamespace(data={'mode':'professional','chat_mode':'assistant','media_model':{'id':'qwen-image','kind':'image'}})
        tools.permissions='readonly'
        names={item['function']['name'] for item in tools.schemas()}
        self.assertEqual(names,{'generate_image','edit_image','edit_images_batch','inspect_media_artifact'})

    def test_assistant_exposes_only_selected_video_tools_in_readonly_chat(self):
        tools=Tools.__new__(Tools)
        tools.s=SimpleNamespace(data={'mode':'professional','chat_mode':'assistant','media_model':{'id':'wan22-t2v','kind':'video'}})
        tools.permissions='readonly'
        names={item['function']['name'] for item in tools.schemas()}
        self.assertEqual(names,{'generate_video','edit_video','inspect_media_artifact'})

    def test_batch_keeps_successes_and_publishes_each_result_when_one_image_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve();refs=[]
            for index in range(3):
                path=root/f'input-{index}.png';path.write_bytes(b'input');refs.append(str(path))
            media=Mock();calls=[]
            def run(mode,operation,args,project):
                calls.append(args['reference'])
                if len(calls)==2:raise RuntimeError('one image rejected')
                output=project/'artifacts'/f'result-{len(calls)}.png';output.parent.mkdir(exist_ok=True);output.write_bytes(b'output')
                return {'files':[str(output)]}
            media.run.side_effect=run;updates=[];events=[]
            tools=Tools.__new__(Tools)
            tools.s=SimpleNamespace(data={'mode':'professional','chat_mode':'assistant','media_model':{'id':'qwen-image','kind':'image'},'personal':True},save=lambda:None)
            tools.permissions='readonly';tools.c={};tools.project=root;tools.path=lambda value:Path(value);tools.notify=events.append;tools.stopped=lambda:False
            tools.media_ready=lambda files:updates.extend(files)
            with patch('rkt_agent.tools.Media',return_value=media):
                result=json.loads(tools._run('edit_images_batch',{'prompt':'pencil style','references':refs}))
            self.assertEqual(result['requested'],3);self.assertEqual(result['completed'],2);self.assertTrue(result['partial'])
            self.assertEqual(len(result['failed']),1);self.assertEqual(len(updates),2)
            self.assertEqual(len(tools.s.data['media_artifacts']),2);self.assertEqual(len(calls),3)


if __name__=='__main__':unittest.main()
