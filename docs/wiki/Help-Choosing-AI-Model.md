# Choosing a Local Metadata Model

Open **Plug-in Manager → StyleAI → Manage Local Models…**. SigLIP2 powers
search and learned editing. The optional local model describes existing
photos in text. It returns captions, titles, alt text and keywords. It never
creates or edits images. Select one of the three radio buttons under
**Photo metadata (optional)**. Choose **Disabled** to turn off image description.

## Built-in llama.cpp

Choose **StyleAI · Built-in llama.cpp**. Start with 3B if memory is limited.
Both choices run in the StyleAI service without another app or server port.

| Model | Total disk space including projector |
| --- | --- |
| [Qwen2.5-VL 3B Instruct](https://huggingface.co/unsloth/Qwen2.5-VL-3B-Instruct-GGUF/tree/20ce64893974f3faa729fe3dbdd70f8cabc2523c) | 3.27 GB |
| [Qwen2.5-VL 7B Instruct](https://huggingface.co/unsloth/Qwen2.5-VL-7B-Instruct-GGUF/tree/68bb8bc4b7df5289c143aaec0ab477a7d4051aab) | 6.04 GB |

1. Choose a default model. **Installed** means StyleAI found and verified both
   the Q4_K_M GGUF and its matching `mmproj-F16.gguf` in the Hugging Face Hub
   cache. The first check can take time while reading the files.
2. If prompted, click **Download**. The button shows the missing amount.
   Keep Lightroom open. Closing the dialog leaves the download running.
3. Click **Save** once installed. **Prepare Photos → Metadata Settings** and
   the metadata benchmark list installed models from the saved source.
   **Cancel** keeps your previous selection and leaves cached files in place.

StyleAI uses the service's Hugging Face Hub cache, normally
`~/.cache/huggingface/hub`. Set `HF_HUB_CACHE` or `HF_HOME` in the service
environment before startup to use a custom location. The same files in other
revisions of the listed repositories can be reused when SHA-256 hashes match.
Different quantizations, other projector variants and private app libraries
are outside this catalog. StyleAI leaves shared cache cleanup to the user.

## Local OpenAI-compatible API (advanced)

Use this option for a model you run on the same computer as Lightroom.
You manage the server and model. StyleAI does not start other apps, search
ports or request a model list. After an upgrade, previous app-specific
selections become **Disabled**. Choose a source explicitly to resume tagging.

1. Start a trusted local server with an open-weights model that accepts
   images. Verify that it processes photos locally and keeps requests on
   this computer.
2. In **Manage Local Models…**, select **Local OpenAI-compatible API (advanced)**
   to reveal the connection fields. Enter the **API base URL**, for example
   `http://127.0.0.1:8080/v1`. Replace the port with your server’s port.
3. In **Model ID**, enter the exact model name your server expects. Include any
   required namespace, variant or quantization suffix.
4. If the server requires authentication, enter its **API key** without the
   `Bearer` prefix. Otherwise leave the field blank. Changing the URL clears
   this field so you can enter the key for the new endpoint.
5. Optionally click **Test connection**. StyleAI sends a red square and a fixed
   prompt asking for its color. The test uses no catalog image or metadata.
6. Click **Save**. The saved ID is the custom choice for Prepare Photos and
   the metadata benchmark. **Configured** means the settings are valid locally.
   Saving does not require the server to be running. **Cancel** keeps the
   previous settings.

Lightroom encrypts the key on Save. To remove a saved key, clear the field
and save. Switching modes keeps the saved key for the same URL.

Your server controls sampling, context and output length for captioning,
connection tests and benchmarks. StyleAI sends only the model ID, messages
(including the image and instructions) and the required JSON response schema.

### Server requirements

Use HTTP with an explicit port and `127.0.0.1`, `localhost` or `[::1]`.
StyleAI resolves `localhost` to IPv4 loopback. Port 19819 belongs to StyleAI.
Remote and LAN hosts, credentials in URLs, query strings, fragments and
redirects are unsupported. If supplied, the key is sent in the
`Authorization: Bearer` header.

StyleAI posts to `/chat/completions` under the base path. With no path it
uses `/v1`. The server must default to non-streaming chat and accept a JPEG data URL in
an `image_url` content part, and `response_format` with `type: json_schema`.
The response must contain JSON text in `choices[0].message.content`.

For connection errors, see [Troubleshooting](Troubleshooting#metadata-model-is-unavailable-or-slow).
A successful color test does not guarantee reliable output for more complex
keyword schemas. Try two distinct photos in a disposable catalog and verify
each caption describes its own image.
