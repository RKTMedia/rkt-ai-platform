"""Comfy API graphs for the configured Qwen Image model family."""


def specification(model, encoder, vae, fast=False, edit=False, family=None, turbo_lora=None):
    def n(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}

    if family != "omni_v0.2":
        graph = {
            "1": n("UNETLoader", unet_name=model, weight_dtype="default"),
            "2": n("CLIPLoader", clip_name=encoder, type="qwen_image", device="default"),
            "3": n("VAELoader", vae_name=vae),
            "4": n("TextEncodeQwenImage21", clip=["2", 0], prompt="", negative_prompt="", resolution=1024),
            "5": n("EmptyLatentImage", width=1024, height=1024, batch_size=1),
            "6": n(
                "KSampler", model=["1", 0], positive=["4", 0], negative=["4", 1], latent_image=["5", 0],
                seed=1, steps=8 if fast else 25, cfg=1.0, sampler_name="euler", scheduler="simple", denoise=1.0,
            ),
            "7": n("VAEDecode", samples=["6", 0], vae=["3", 0]),
            "8": n("SaveImage", images=["7", 0], filename_prefix="rkt-agent"),
        }
        mapping = {
            "prompt": [["4", "prompt"]], "negative": [["4", "negative_prompt"]],
            "width": [["5", "width"]], "height": [["5", "height"]],
            "seed": [["6", "seed"]], "prefix": [["8", "filename_prefix"]],
        }
        if edit:
            graph["9"] = n("LoadImage", image="reference.png")
            graph["4"]["inputs"].update({"images.image_1": ["9", 0], "vae": ["3", 0]})
            mapping["reference"] = [["9", "image"]]
        return {"research_only": True, "graph": graph, "map": mapping}

    graph = {
        "1": n("UNETLoader", unet_name=model, weight_dtype="default"),
        "2": n("CLIPLoader", clip_name=encoder, type="qwen_image", device="default"),
        "3": n("VAELoader", vae_name=vae),
        "4": n("TextEncodeQwenImage21", clip=["2", 0], prompt="", negative_prompt=" ", resolution=1024),
        "5": n("EmptyLatentImage", width=1024, height=1024, batch_size=1),
        "6": n(
            "KSampler", model=["11", 0], positive=["4", 0], negative=["4", 1], latent_image=["5", 0],
            seed=1, steps=8 if fast else 35, cfg=1.0 if fast else 5.0,
            sampler_name="er_sde", scheduler="simple", denoise=1.0,
        ),
        "7": n("VAEDecode", samples=["6", 0], vae=["3", 0]),
        "8": n("SaveImage", images=["7", 0], filename_prefix="rkt-agent"),
        "10": n("QwenImage21Cache", model=["1", 0], device="auto", dtype="default"),
        "11": n(
            "ModelSamplingFlux", model=["10", 0], max_shift=0.6935483870967742, base_shift=0.5,
            width=1024, height=1024,
        ),
    }
    if fast:
        if not turbo_lora:
            raise ValueError("Omni v0.2 fast mode requires its matching 8-step Turbo LoRA")
        graph["9"] = n(
            "LoraLoaderBypassModelOnly", model=["1", 0], lora_name=turbo_lora, strength_model=1.0,
        )
        graph["10"]["inputs"]["model"] = ["9", 0]

    mapping = {
        "prompt": [["4", "prompt"]], "negative": [["4", "negative_prompt"]],
        "width": [["5", "width"], ["11", "width"]],
        "height": [["5", "height"], ["11", "height"]],
        "seed": [["6", "seed"]], "prefix": [["8", "filename_prefix"]],
    }
    if edit:
        graph["12"] = n("LoadImage", image="reference.png")
        graph["4"]["inputs"].update({"images.image_1": ["12", 0], "vae": ["3", 0]})
        mapping["reference"] = [["12", "image"]]
    return {"research_only": True, "negative_default": " ", "graph": graph, "map": mapping}
