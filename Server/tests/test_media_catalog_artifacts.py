import json, struct, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SERVER=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SERVER))
sys.path.insert(0,str(SERVER/'Agent'))
from rkt_agent.media_artifact import describe
from rkt_agent.wan import graph
from rkt_control.media_catalog import catalog
from rkt_control.operations import retired_model
from rkt_control.compute import model_config


class MediaCatalogTests(unittest.TestCase):
    def test_artifact_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'result.png'
            p.write_bytes(b'\x89PNG\r\n\x1a\n'+b'\0'*8+struct.pack('>II',640,480))
            self.assertEqual((describe(p)['width'],describe(p)['height']),(640,480))

    def test_catalog_lists_components_without_claiming_residency(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'models'/'diffusion_models';root.mkdir(parents=True)
            (root/'image_int8_convrot.safetensors').write_bytes(struct.pack('<Q',2)+b'{}')
            c={'paths':{'comfy_root':d},'media':{'qwen':{'quality':'image_int8_convrot.safetensors'}}}
            rows=catalog(c,True)
            self.assertEqual(len(rows),3)
            self.assertIsNone(rows[0]['resident'])
            self.assertEqual(rows[0]['quantization'],'INT8')
            self.assertTrue(rows[0]['components'][0]['installed'])
            self.assertEqual(rows[1]['runtime_options']['default_output_fps'],30)

    def test_retired_aliases_and_frame_bounds(self):
        c={'residency':{'retired_models':['qwen4-35b-a3b']},'backend':{'model':'atomicchat'}}
        self.assertTrue(retired_model(c,'QWEN4-35B-A3B:BOOST'))
        self.assertFalse(retired_model(c,'atomicchat'))
        with self.assertRaises(ValueError):model_config(SimpleNamespace(cfg=lambda:c),'qwen4-35b-a3b')
        with patch('rkt_control.operations.model_catalog',return_value={'models':[{'id':'ComfyUI · image','backend':'comfy'}]}):
            with self.assertRaises(ValueError):model_config(SimpleNamespace(cfg=lambda:c),'ComfyUI · image')
        for n in (300,240,80,True):
            with self.assertRaises(ValueError):graph('','',832,480,n,1,'test')
        self.assertEqual(graph('','',832,480,81,1,'test')['15']['inputs']['fps'],16.0)


if __name__=='__main__':unittest.main()
