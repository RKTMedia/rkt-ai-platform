import io, sys, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"Agent"))
from rkt_agent.backend import Backend
from rkt_agent.video_output import settings, filters

class ObservabilityVideoTests(unittest.TestCase):
    def test_openai_usage_requested_and_measured(self):
        frames=(b'data: {"choices":[{"delta":{"content":"hi"}}]}\n'
                b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"completion_tokens":12,"prompt_tokens":20},"timings":{"predicted_ms":600,"prompt_ms":100,"prompt_n":5}}\n'
                b'data: [DONE]\n')
        c={'kind':'openai','model':'test','temperature':0.2,'url':'http://localhost/v1','timeout':5}
        with patch('rkt_agent.backend.request',return_value=io.BytesIO(frames)) as req:
            _,u=Backend(c).chat([{'role':'user','content':'hello'}],[],1024)
        self.assertTrue(req.call_args.args[1]['stream_options']['include_usage'])
        self.assertEqual(u['tokens_per_second'],20)
        self.assertEqual(u['processed_prompt_tokens'],5)
    def test_delivery_is_separate_from_sampling(self):
        self.assertEqual(settings({}),(720,30))
        self.assertIn('fps=30,scale=1280:720',filters({},832,480))
        self.assertIn('fps=60,scale=1080:1920',filters({'width':1080,'height':1920,'fps':60},480,832))
        self.assertEqual(settings({'fps':300,'resolution':4320}),(4320,300))
        self.assertIn('fps=120,scale=3840:2160',filters({'resolution':2160,'fps':120},960,544))
        for args in ({'fps':0},{'resolution':-1},{'fps':True}):
            with self.assertRaises(ValueError):settings(args)
if __name__=="__main__":unittest.main()
