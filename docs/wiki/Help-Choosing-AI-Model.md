# Choosing a Local Metadata Model

The model selector in **Prepare Photos → Metadata Settings** lists models from
the selected local runtime running on the same computer. These models generate text
metadata only; they do not train or apply learned edits.

Choose the runtime under **Plug-in Manager → StyleAI → Local metadata API**.
For the runtimes listed below, start the server on the Lightroom computer before
opening the model selector. Use a locally installed instruction-following vision model.

| Runtime | Local setup | Models offered |
| --- | --- | --- |
| Magnitude | Start the Magnitude desktop app or run `magnitude serve`. StyleAI uses `127.0.0.1:10100/inference/v1`. | Models whose catalog entry lists image input and supports text output. |
| llama.cpp | Run `llama-server -m MODEL.gguf --mmproj PROJECTOR.gguf --host 127.0.0.1 --port 8080` with matching local model and projector files. | Models reporting image input, including older single-model servers reporting vision in `/props`. |
| MLX-VLM (Apple Silicon) | Run `mlx_vlm.server --model /path/to/local/vision-model --host 127.0.0.1 --port 8081`. Use a version whose `/v1/models` includes the `loaded` field. | Loaded models. When the catalog omits modalities, select a model you have verified accepts images. |
| Unsloth Desktop (Unsloth Studio) | Start Studio on `127.0.0.1:8888`. In **Settings → API Keys → Keyless API access**, enable **Chat and inference** on the loopback listener. Load a local vision model in Studio. | Loaded local models reporting image input and text output, or the active GGUF model when Studio confirms vision support through `/props`. |

If the Unsloth model list is empty, check the API access setting, confirm that Studio is listening on port 8888, and load a vision GGUF with its matching projector. Studio versions that omit model modalities must expose the active model ID and vision capability through `/props`. StyleAI excludes text models, unloaded models, aliases and external connections.

For a Lightroom check, select two visually different photos in a test catalog,
open **Prepare Photos → Metadata Settings**, select the model and request keywords
and a caption. Verify that each result describes its own photo. Repeat for each runtime.

LM Studio entries include provider-reported parameter size, quantization,
runtime format, and publisher when its native local model API exposes them. The
exact model key remains the value sent to LM Studio. If the richer native API
is unavailable, StyleAI falls back to the SDK catalog and displays the identity
details available there; this does not affect inference. Safetensors-backed LM
Studio models are labeled **MLX**, matching LM Studio's common GGUF/MLX
distribution terminology.

Choose a vision-capable, instruction-following model that fits comfortably in
available VRAM or unified memory. A model that triggers swap usually has worse
end-to-end throughput than a smaller model. Compare candidates on a fixed,
representative photo set using:

- primary-subject and species/object accuracy;
- unsupported-detail and background-noise rate;
- keyword specificity and duplication;
- title, caption, and alt-text usefulness;
- structured-response reliability;
- cold-start latency, per-photo latency, and peak memory.

Start with a current 4B-class quantized vision model on modest hardware and an
8B–12B-class model only when measured memory headroom is comfortable. Model
names and quantizations change frequently, so use the provider's current vision
model catalog rather than treating a hard-coded name as a compatibility list.

On Apple Silicon, compare LM Studio MLX and Ollama/GGUF variants on the actual
machine. The fastest runtime is not always the best metadata producer, and
local LLM requests are intentionally serialized to avoid GPU context switching
and unified-memory thrashing.

See [Ollama Setup](Help-Ollama-Setup) and [LM Studio Setup](Help-LM-Studio-Setup).
