"""Focused checks for shared ComfyUI weights and default-version migration."""
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch

from scripts import local_ai

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVICE_DIR = REPO_ROOT / "services" / "comfyui"
MANIFEST = tomllib.loads((SERVICE_DIR / "service.toml").read_text())
IMAGE = next(model for model in MANIFEST["models"] if model["name"] == "minimax-h3-image")


class MiniMaxH3ImageBundleTest(unittest.TestCase):
    def test_shared_video_encoder_satisfies_image_bundle(self):
        with TemporaryDirectory() as tmp:
            env = {"HF_REPOS_ROOT": tmp}
            image_root = local_ai.model_destination(IMAGE, env)
            for rel in (
                "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors",
                "vae/minimax_h3_image_vae_fp16.safetensors",
            ):
                path = image_root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            self.assertFalse(local_ai.model_complete(IMAGE, env))

            shared_encoder = Path(tmp) / "Comfy-Org/MiniMax-H3/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
            shared_encoder.parent.mkdir(parents=True, exist_ok=True)
            shared_encoder.touch()
            self.assertTrue(local_ai.model_complete(IMAGE, env))
            self.assertEqual(local_ai.model_missing(IMAGE, env), [])

    def test_download_omits_encoder_only_if_reusable(self):
        with TemporaryDirectory() as tmp:
            env = {"HF_REPOS_ROOT": tmp}
            with patch.object(local_ai, "run_command") as cmd:
                local_ai.download_huggingface(IMAGE, SERVICE_DIR, env)
            args = cmd.call_args.args[0]
            self.assertIn("text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", args)

            shared_encoder = Path(tmp) / "Comfy-Org/MiniMax-H3/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
            shared_encoder.parent.mkdir(parents=True, exist_ok=True)
            shared_encoder.touch()
            with patch.object(local_ai, "run_command") as cmd:
                local_ai.download_huggingface(IMAGE, SERVICE_DIR, env)
            args = cmd.call_args.args[0]
            self.assertNotIn("text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", args)
            self.assertIn("diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors", args)
            self.assertIn("vae/minimax_h3_image_vae_fp16.safetensors", args)

    def test_old_defaults_upgrade_without_overwriting_custom_pins(self):
        template = SERVICE_DIR / ".env.template"
        previous_defaults = MANIFEST["config"]["previous_defaults"]
        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / ".env"
            for schema, ref in [(2, "v0.31.0"), (3, "v0.45.0")]:
                with self.subTest(ref=ref):
                    destination.write_text(
                        f"LOCAL_AI_SERVICE_CONFIG_VERSION={schema}\n"
                        f"COMFYUI_IMAGE=local/comfyui:{ref}\n"
                        f"COMFYUI_REF={ref}\n"
                        "COMFYUI_PORT=8199\n"
                        "COMFYUI_MODEL_BUNDLES=minimax-h3-image\n"
                        "PRIMARY_GPU=1\n"
                    )
                    local_ai.install_env_from_template(
                        destination, template, label="test", force_edit=False,
                        accept_defaults=True, previous_defaults=previous_defaults,
                    )
                    values = local_ai.parse_env(destination)
                    self.assertEqual(values["LOCAL_AI_SERVICE_CONFIG_VERSION"], "4")
                    self.assertEqual(values["COMFYUI_REF"], "v0.48.0")
                    self.assertEqual(values["COMFYUI_IMAGE"], "local/comfyui:v0.48.0")
                    self.assertEqual(values["COMFYUI_PORT"], "8199")
                    self.assertEqual(values["COMFYUI_MODEL_BUNDLES"], "minimax-h3-image")
                    self.assertEqual(values["PRIMARY_GPU"], "1")

            destination.write_text(
                "LOCAL_AI_SERVICE_CONFIG_VERSION=3\n"
                "COMFYUI_IMAGE=local/comfyui:custom\n"
                "COMFYUI_REF=v0.32.0\n"
            )
            local_ai.install_env_from_template(
                destination, template, label="test", force_edit=False,
                accept_defaults=True, previous_defaults=previous_defaults,
            )
            values = local_ai.parse_env(destination)
            self.assertEqual(values["COMFYUI_REF"], "v0.32.0")
            self.assertEqual(values["COMFYUI_IMAGE"], "local/comfyui:custom")

    def test_scalar_previous_default_still_supported(self):
        template = SERVICE_DIR / ".env.template"
        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / ".env"
            destination.write_text("COMFYUI_REF=v0.45.0\n")
            result = local_ai.render_template_with_existing(
                template, destination, previous_defaults={"COMFYUI_REF": "v0.45.0"},
            )
            self.assertIn("COMFYUI_REF=v0.48.0\n", result)


IDEOGRAM = next(model for model in MANIFEST["models"] if model["name"] == "ideogram-4.6")
IDEOGRAM_FILES = [
    "diffusion_models/ideogram_4.6_int8_convrot.safetensors",
    "text_encoders/qwen3vl_8b_int8_convrot.safetensors",
    "vae/flux2-vae.safetensors",
    "loras/qwen3vl_8b_ideogram_4.6_magic_prompt_lora_bf16.safetensors",
]


class Ideogram46BundleTest(unittest.TestCase):
    def test_optional_selection(self):
        self.assertEqual(local_ai.selected_model_names(MANIFEST, {}, []), set())
        self.assertEqual(local_ai.selected_model_names(
            MANIFEST, {"COMFYUI_MODEL_BUNDLES": "minimax-h3-image"}, ["ideogram-4.6"],
        ), {"minimax-h3-image", "ideogram-4.6"})
        self.assertEqual(local_ai.selected_model_names(
            MANIFEST, {"COMFYUI_MODEL_BUNDLES": "ideogram-4.6"}, [],
        ), {"ideogram-4.6"})

    def test_download_selects_only_four_files_and_checks_each(self):
        self.assertEqual(IDEOGRAM["include"], IDEOGRAM_FILES)
        self.assertEqual(IDEOGRAM["check_files"], IDEOGRAM_FILES)
        with TemporaryDirectory() as tmp:
            env = {"HF_REPOS_ROOT": tmp}
            root = local_ai.model_destination(IDEOGRAM, env)
            self.assertEqual(root, Path(tmp) / "ideogram-ai/Ideogram-4.6-dev-Comfy")
            self.assertFalse(local_ai.model_complete(IDEOGRAM, env))
            with patch.object(local_ai, "run_command") as cmd:
                local_ai.download_huggingface(IDEOGRAM, SERVICE_DIR, env)
            args = cmd.call_args.args[0]
            self.assertIn("ideogram-ai/Ideogram-4.6-dev-Comfy", args)
            self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == "--include"], IDEOGRAM_FILES)
            for rel in IDEOGRAM_FILES:
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                self.assertIn(str(path), local_ai.model_missing(IDEOGRAM, env))
                path.touch()
            self.assertTrue(local_ai.model_complete(IDEOGRAM, env))
            with patch.object(local_ai, "run_command") as cmd:
                local_ai.provision_model(IDEOGRAM, SERVICE_DIR, env)
            cmd.assert_not_called()

    def test_default_version_consistent(self):
        template = local_ai.parse_env(SERVICE_DIR / ".env.template")
        ref = template["COMFYUI_REF"]
        image = template["COMFYUI_IMAGE"]
        self.assertEqual(ref, "v0.48.0")
        self.assertIn(f"ARG COMFYUI_REF={ref}", (SERVICE_DIR / "Dockerfile").read_text())
        compose = (SERVICE_DIR / "compose.yaml").read_text()
        self.assertIn("${COMFYUI_REF:-" + ref + "}", compose)
        self.assertIn("${COMFYUI_IMAGE:-" + image + "}", compose)
        mapping = (SERVICE_DIR / "extra_model_paths.yaml").read_text()
        self.assertIn("ideogram_4_6:\n  base_path: " + IDEOGRAM["container_path"] + "\n"
                      "  diffusion_models: diffusion_models\n  text_encoders: text_encoders\n"
                      "  vae: vae\n  loras: loras\n", mapping)


if __name__ == "__main__":
    unittest.main()
