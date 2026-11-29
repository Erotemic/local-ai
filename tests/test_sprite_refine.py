"""CPU-only geometry invariants and native ComfyUI API contract smoke tests."""
from __future__ import annotations
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import httpx
import numpy as np
from PIL import Image, ImageDraw

SERVICE = Path(__file__).resolve().parents[1] / "services/sprite-refine"
sys.path.insert(0, str(SERVICE))
import sprite_refine as sr
import server
from fastapi.testclient import TestClient


def sample():
    im = Image.new("RGBA", (103, 67), (0,0,0,0))
    d = ImageDraw.Draw(im)
    d.rectangle((10,10,42,60), fill=(70,130,30,255))
    d.line((42,10,70,60), fill=(50,90,20,100), width=4)
    manifest = {"schema": "sprite-refine.fixture.v1", "kind": "animation", "canvas_size": list(im.size), "cells": [{"rect_xywh":[0,0,*im.size], "duration_ms": 75, "landmarks":{"wrist":[33.25,39.0]}}]}
    return im, sr.png_bytes(im), json.dumps(manifest).encode()


class TestSpriteRefine(unittest.TestCase):
    def test_identity_contract(self):
        im, data, meta = sample()
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp) / "job"
            result = sr.run_job(job, data, sr.Settings(backend="identity"), meta)
            self.assertTrue(result["alpha_exact"])
            self.assertTrue(result["geometry_byte_exact"])
            self.assertEqual(result["foreground_rgb_mae_0_255"], 0)
            self.assertEqual((job / "geometry.json").read_bytes(), meta)
            self.assertTrue(np.array_equal(np.asarray(im), np.asarray(Image.open(job / "refined.png"))))
            self.assertTrue((job / "animation-preview.gif").is_file())
            with zipfile.ZipFile(sr.bundle(job)) as z:
                self.assertIn("review.png", z.namelist())
                self.assertIn("animation-preview.gif", z.namelist())

    def test_restore_non_square_padding_and_fractional_alpha(self):
        im, _, _ = sample()
        _, canvas = sr.prepare(im, sr.Settings(work_size=256))
        raw = Image.new("RGB", canvas.work_size, (240, 0, 20))
        out, registered = sr.restore(im, raw, canvas, True)
        a,b = np.asarray(im), np.asarray(out)
        self.assertEqual(out.size, im.size)
        self.assertTrue(np.array_equal(a[...,3],b[...,3]))
        self.assertTrue(np.array_equal(a[a[...,3]<255],b[a[...,3]<255]))
        self.assertEqual(out.getpixel((20,20)), (240,0,20,255))
        self.assertGreater(sr.metrics(im,out,registered)["raw_background_non_gray_fraction_threshold_24"],.99)
        with self.assertRaises(sr.RefinementError):
            sr.restore(im, Image.new("RGB", (1,1)), canvas, True)

    def test_graphs_and_native_api(self):
        im, data, meta = sample()
        for backend in ("sdxl-img2img", "sdxl-canny", "h3-image"):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as tmp:
                settings = sr.Settings(backend=backend, work_size=256)
                _, canvas = sr.prepare(im, settings)
                observed = []
                def handler(request):
                    path = request.url.path
                    observed.append(path)
                    if path == "/upload/image":
                        return httpx.Response(200, json={"name":"test.png","subfolder":"sprite-refine"})
                    if path == "/object_info":
                        return httpx.Response(200, json={n["class_type"]:{"input":{}} for n in sr.graph(settings,"sprite-refine/test.png",canvas).values()})
                    if path == "/prompt":
                        g = json.loads(request.content)["prompt"]
                        self.assertEqual(g["1"]["inputs"]["image"],"sprite-refine/test.png")
                        if backend == "h3-image":
                            self.assertEqual(g["5"]["inputs"]["images.image_1"], ["1",0])
                            self.assertEqual(g["7"]["inputs"]["steps"],6)
                        if backend == "sdxl-canny":
                            self.assertEqual(g["12"]["inputs"]["image"],["10",0])
                        return httpx.Response(200,json={"prompt_id":"fake-id"})
                    if path == "/history/fake-id":
                        return httpx.Response(200,json={"fake-id":{"outputs":{"9":{"images":[{"filename":"result.png","subfolder":"sprite-refine","type":"output"}]}},"status":{"status_str":"success"}}})
                    if path == "/view":
                        return httpx.Response(200,content=sr.png_bytes(Image.new("RGB",canvas.work_size,(240,0,20))))
                    raise AssertionError(path)
                client = sr.ComfyClient("http://test",10,transport=httpx.MockTransport(handler))
                job = Path(tmp)/"job"
                result=sr.run_job(job,data,settings,meta,client=client)
                self.assertTrue(result["alpha_exact"])
                self.assertTrue(result["geometry_byte_exact"])
                self.assertGreater(result["foreground_rgb_mae_0_255"],0)
                self.assertEqual(observed,["/upload/image","/object_info","/prompt","/history/fake-id","/view"])
                self.assertTrue((job/"workflow.json").is_file())
                self.assertTrue((job/"comfy-history.json").is_file())

    def test_http_roundtrip(self):
        im, data, meta = sample()
        with tempfile.TemporaryDirectory() as tmp, patch.object(server,"ROOT",Path(tmp)):
            with TestClient(server.app) as api:
                r=api.post("/v1/refine", files={"source":("source.png",data,"image/png"),"geometry":("geometry.json",meta,"application/json")}, data={"settings":json.dumps({"backend":"identity"})})
                self.assertEqual(r.status_code,200,r.text)
                result=r.json()
                download=api.get(result["bundle"])
                self.assertEqual(download.status_code,200)
                with zipfile.ZipFile(io.BytesIO(download.content)) as z:
                    self.assertEqual(z.read("geometry.json"),meta)
                self.assertEqual(api.get("/v1/jobs/bogus/bundle").status_code,404)
                bad=api.post("/v1/refine",files={"source":("bad.png",b"not png","image/png")},data={"settings":"{}"})
                self.assertEqual(bad.status_code,400)

    def test_wrong_geometry_canvas_is_rejected(self):
        im,data,meta=sample()
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            sr.run_job(Path(tmp)/"bad", data, sr.Settings(backend="identity"), b'{"canvas_size":[1,2]}')


if __name__ == "__main__":
    unittest.main()
