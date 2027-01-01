# ChatImg Documentation

<p align="center">
  <img src="assets/chatimg-logo.png" alt="ChatImg logo" width="120" />
</p>

ChatImg is the ChatArch image-generation package. It carries the provider implementations previously exposed by the decoupled `chattool image` surface.

## Image workbench

`chatimg channels` lists model IDs and supported sizes from local settings. Running `chatimg gen` or submitting the web form explicitly requests one image. Remote providers may charge for a request even after a timeout. Check billing before retrying.

```bash
python -m pip install 'ChatImg[web]'
chatimg channels
chatimg serve
```

The default startup requires login. Supply `CHATIMG_WEB_EMAIL` and `CHATIMG_WEB_PASSWORD` securely through the process environment, then open `http://127.0.0.1:18096` and sign in. For local development, use `chatimg serve --dev-no-auth`. This mode only accepts IPv4 or IPv6 loopback addresses such as `127.0.0.1` or `::1`, serves the full workbench on loopback without an account or password, and keeps browser-session CSRF checks. It cannot be combined with `--profile`. Normal startup stores history and output under `$CHATARCH_HOME/chatimg/web`; dev mode uses the separate `$CHATARCH_HOME/chatimg/web-dev` directory, with `~/.chatarch` as the default root. Choose a model and size, edit a reference, revisit saved work or download a PNG. With ChatShare configured, confirming Share makes the image public to anyone with the link. Set `CHATIMG_WEB_URL` to the external HTTPS origin behind a reverse proxy. Optional HTTPS links to other workbenches use `CHATIMG_VIDEO_URL` and `CHATIMG_VOICE_URL`.

Configure only the channels you use. Extension keys come from the active ChatEnv `ChatImg` profile with process environment overrides. Administrators can also manage multiple GPT Codex / OpenAI API-key upstreams and extension toggles directly in the built-in Channel Manager UI: settings are atomically saved in `<data_dir>/channels.json` (`0600`, never echoed to browsers), hot-reload without restarting, and support zero-billing `GET /models` connectivity probes. Guests are strictly restricted to the administrator-selected guest-allowed default channel for plain text-to-image; manual channel selection, paid API-key channels, edits and channel management remain admin-only.

| Model | Configuration |
| --- | --- |
| `gpt-image-2-low` and presets | `OPENAI_API_KEY` and `OPENAI_API_BASE` in the OpenAI profile. Set `CHATIMG_OPENAI_PROFILE` to select a web profile and `CHATIMG_OPENAI_API_MODE=responses` for Responses |
| `kling-image-4.0` | `CHATIMG_KLING_API_KEY` for one 2K image through the [mainland Kling developer API](https://klingai.com/document-api/api/image/4-0/image-generation). Separate API access and quota required |
| `ark:doubao-seedream-5-0-260128` and variants | `CHATIMG_ARK_API_KEY` |
| `dashscope:qwen-image-3.0`, `dashscope:wan2.7-image` and variants | `CHATIMG_DASHSCOPE_API_KEY` |
| `local:qwen-image` | Set `CHATIMG_QWEN_DIR` for generation and/or `CHATIMG_QWEN_EDIT_DIR` for editing to absolute paths of offline Diffusers directories containing `model_index.json`. An edit-only configuration requires a reference. Install torch, diffusers, transformers and accelerate on the CUDA host |

```bash
chatimg gen "A mountain at dawn" --model kling-image-4.0 --size 16:9 -o mountain.png -I
chatimg gen "Switch the light to dusk" --model gpt-image-2-medium --reference input.jpg -o dusk.png -I
```

Supply one still PNG, JPEG or WebP with `--reference`, up to 2 MiB and 10 megapixels. Web edits and extension channels require an administrator. They share a default budget of 12 submissions per account per UTC day, including upstream failures. Change `CHATIMG_STUDIO_LIMIT` to adjust the limit or use 0 to disable these features. The limit excludes CLI calls and plain GPT text-to-image requests.

To migrate from ChatSite Image, run `chatimg serve --profile web` with an existing ChatSiteImage profile named `web`. This keeps ChatLogin sessions, history, original image links and guest GPT text-to-image access. Guest images are accessible by link. New signed-in results require the owner's session. ChatSite installation is optional.

## Providers

- `codex` / `openai-codex`
- `pollinations`
- `siliconflow`
- `huggingface`
- `liblib`
- `tongyi`

## Common commands

```bash
chatimg --help
chatimg --version
chatimg --tree
chatimg --tree-brief
chatimg openai generate "a small red apple icon" -o apple.png
chatimg codex auth-status --profile work
chatimg codex auth-refresh --profile work
chatimg codex list-models
chatimg pollinations list-models
```

`chatimg --tree` includes parameter signatures by default. `chatimg --tree-brief` keeps command nodes and descriptions while omitting signatures. Both views use the public CLI name `chatimg` as the root.

Generation examples:

```bash
chatimg openai generate "a watercolor fox in the snow" --model gpt-image-2-medium --size 1024x1024 -o fox.png
chatimg codex generate "a watercolor fox in the snow" --profile work --aspect-ratio square -o fox-codex.png
chatimg pollinations generate "a cyberpunk cat" --model flux --width 512 --height 512 -o cat.png
```

### OpenAI-compatible / CRS API-key images

The `openai` provider follows the OpenAI Images API shape: `POST {OPENAI_API_BASE}/images/generations`. The official base is `https://api.openai.com/v1`, so the full endpoint is `https://api.openai.com/v1/images/generations`.

Images remains the default. Use `--api-mode responses` for a CRS Responses bridge. Its carrier `--host-model` (default `gpt-5.5`, or `OPENAI_API_MODEL`) is independent of the image `--model`. Without `--profile`, precedence is explicit argument, process environment, active ChatEnv profile, then default. A named profile is isolated. API mode uses explicit argument, process environment, active ChatImg profile, then `images`. This path never reads OAuth token files or retries automatically; unsupported Responses options are rejected before HTTP.

```bash
chatenv use -t oai apple
chatimg openai generate "a small red apple icon" -o apple.png
```

For CRS API-key acceptance, first call a regular Responses model with the same key, then call the Images API. The `openai` provider only reads `OPENAI_API_KEY` and never falls back to an access token:

```bash
chatimg openai generate \
  --api-mode responses --profile work --host-model gpt-5.5 \
  "A simple orange paper airplane over a pale blue grid, no text" \
  --model gpt-image-2-low \
  --quality low \
  --size 1024x1024 \
  -o generated/crs-api-key-image.png
```

### Codex / GPT Image2 verified examples

The `codex` provider uses the ChatGPT/Codex OAuth-backed Responses API. The request payload uses the `image_generation` tool with model `gpt-image-2`. It is not the external Codex CLI.

`chatimg codex` now reuses ChatEnv's shared `OpenAI` profile and runtime token-store, so users no longer maintain a separate Codex env file:

- Runtime token-store: `~/.chatarch/tokens/OpenAI/<profile>.json`, containing dynamic access/refresh token state. These values have the highest priority.
- Stable seed: `~/.chatarch/envs/OpenAI/<profile>.env` (`default` uses active `OpenAI/.env`), used only for OAuth/backend/model seed or fallback values.
- Common seed fields: `OPENAI_OAUTH_BASE_URL`, `CHATGPT_BACKEND_BASE_URL`, `OPENAI_API_MODEL`, and `OPENAI_IMAGE_MODEL`.
- The request URL defaults to `${CHATGPT_BACKEND_BASE_URL}/codex/responses`.
- The `openai`/`crs` API-key provider still reads only `OPENAI_API_KEY` and never falls back to OAuth tokens.

Specify the OpenAI profile explicitly when needed:

```bash
chatimg codex auth-status --profile work
chatimg codex auth-refresh --profile work
chatimg codex generate "a small orange paper airplane" \
  --profile work \
  --host-model gpt-5.5 \
  --image-model gpt-image-2-low \
  -o generated/codex-image.png
```

Basic acceptance image:

```bash
chatimg codex generate \
  "A clean minimal ChatImg acceptance test illustration: a friendly robot holding a small picture frame, modern flat design, white background, no text" \
  --image-model gpt-image-2-low \
  --aspect-ratio square \
  -o generated/chatimg-gpt-image2-basic.png \
  --timeout 300
```

Quicksort flowchart:

```bash
chatimg codex generate \
  "Create a clean landscape technical design flowchart explaining quicksort. Use this exact example array: [6, 3, 8, 5, 1, 10, 2]. Pick pivot = 5. Partition correctly: left part [3, 1, 2] labeled < pivot, right part [6, 8, 10] labeled > pivot. Include steps: START, base case length <= 1?, pick pivot, partition array, recursively sort left part, recursively sort right part, concatenate sorted-left + pivot + sorted-right, END. Modern vector style, white background, blue/orange accents, arrows, decision diamond, readable simple English labels. Avoid mathematical mistakes." \
  --image-model gpt-image-2-medium \
  --aspect-ratio landscape \
  -o generated/chatimg-gpt-image2-quicksort-flowchart.png \
  --timeout 300
```

## Local four-image diamond weave

```bash
chatimg collage diamond 1.png 2.png 3.png 4.png -o collage.png
chatimg collage diamond 1.png 2.png 3.png 4.png --tile-height 600 -o large.png
```

Supply exactly four square images, at least 2×2 pixels each, in image 1–4 order. Their sizes may differ; non-square images are rejected rather than silently cropped. Each image is split into TL, TR, BR and BL quadrants, rotated -45°, 45°, 135° and 225°, then stretched into diamonds. Images 1/2 form the first layer; images 3/4 fill an offset layer shifted by half a tile. Each row repeats its first quadrant and retains the cropped boundary layout. This is not a four-panel grid.

The default tile height is 300, with width `int(300 * 1.426)` and a **1921×750** output. `--tile-height` accepts 2–2000. Odd source sizes retain their last row/column; exact half-tile sampling avoids black seams. Source transparency is composited once onto black, producing an RGB image.

This uses Pillow locally: no image-generation API, Key/profile or intermediate files. `-o` is required and supports PNG/JPEG/WebP. Existing outputs, including source images, are never overwritten; select a new filename.

```python
from chatimg.collage import save_diamond_collage

output = save_diamond_collage(
    ["1.png", "2.png", "3.png", "4.png"], "collage.png", tile_height=300
)
```

`create_diamond_collage(images, tile_height=300)` accepts paths or Pillow images and returns a new Pillow RGB image without modifying its inputs. `save_diamond_collage` creates output parents, saves the result and returns its path.

## Python API

```python
from chatimg.image import create_generator

generator = create_generator("codex", profile="work")
result = generator.generate("A cute cat astronaut")
```

## Configuration

ChatImg registers a ChatEnv `chatimg` config type. Run `chatenv test -t chatimg -I` for a side-effect-free schema check.

Main fields: `OPENAI_API_BASE` / `OPENAI_API_KEY` for the OpenAI-compatible Images API; `OPENAI_OAUTH_BASE_URL` / `CHATGPT_BACKEND_BASE_URL` / `OPENAI_API_MODEL` / `OPENAI_IMAGE_MODEL` for the OpenAI profile seed; runtime OAuth tokens live in `tokens/OpenAI/<profile>.json`; other providers use `POLLINATIONS_*`, `SILICONFLOW_*`, `HUGGINGFACE_HUB_TOKEN`, `LIBLIB_*`, `DASHSCOPE_API_KEY`.

## Local preview

```bash
pip install -e ".[docs]"
mkdocs serve
```

CLI tree: [CLI Tree](cli-tree.md).
