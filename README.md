<div align="center">
    <img src="https://raw.githubusercontent.com/ChatArch/ChatImg/main/docs/assets/chatimg-logo.png" alt="ChatImg logo" width="120" />
</div>

<div align="center">
    <a href="https://pypi.python.org/pypi/ChatImg">
        <img src="https://img.shields.io/pypi/v/ChatImg.svg" alt="PyPI version" />
    </a>
    <a href="https://github.com/ChatArch/ChatImg/actions/workflows/ci.yml">
        <img src="https://github.com/ChatArch/ChatImg/actions/workflows/ci.yml/badge.svg" alt="Tests" />
    </a>
    <a href="https://arch.gh.wzhecnu.cn/ChatImg/">
        <img src="https://img.shields.io/badge/docs-mkdocs-blue.svg" alt="Documentation" />
    </a>
</div>

<div align="center">

[English](README.en.md) | [简体中文](README.md)
</div>

# ChatImg

ChatImg 是 ChatArch 的图片生成包，承接原 `chattool image` 中已经解耦的 provider 实现。

当前支持：

- `openai` / `crs`：OpenAI-compatible API-key 生图，兼容默认 Images，并支持显式 Responses 模式。
- `codex` / `openai-codex`：ChatGPT/Codex OAuth image bridge，复用 ChatEnv `OpenAI` profile + runtime token-store，支持 `gpt-image-2-*` preset。
- `pollinations`：Pollinations.ai image URL generation and model listing。
- `siliconflow`：SiliconFlow OpenAI-compatible image generation。
- `huggingface`：Hugging Face Inference image generation。
- `liblib`：LiblibAI signed API generation。
- `tongyi`：通义万相 / DashScope image generation。

## 图片工作台

`chatimg channels` 只检查本地配置，列出模型 ID 和支持的尺寸。使用 `chatimg gen` 或点击工作台的生成按钮才会提交一张图片。远程通道可能扣费，发生超时请先核对账单。

```bash
python -m pip install 'ChatImg[web]'
chatimg channels
chatimg serve
```

默认启动会要求登录。请通过进程环境安全注入 `CHATIMG_WEB_EMAIL` 和 `CHATIMG_WEB_PASSWORD`，然后访问 `http://127.0.0.1:18096`。本机调试可使用 `chatimg serve --dev-no-auth`，该模式只允许绑定 IPv4/IPv6 回环地址（例如 `127.0.0.1` 或 `::1`），在回环地址上直接提供完整工作台而无需账号密码，仍保留浏览器会话的 CSRF 校验；它不能与 `--profile` 一起使用。普通启动的历史与图片保存在 `$CHATARCH_HOME/chatimg/web`，开发模式单独使用 `$CHATARCH_HOME/chatimg/web-dev`，默认根目录为 `~/.chatarch`。工作台支持切换模型与画幅、参考图编辑、历史作品复用、下载和手动分享。配置 ChatShare 后，确认分享会将图片公开给持有链接的人。反向代理请将 `CHATIMG_WEB_URL` 设为外部 HTTPS 入口。可通过 `CHATIMG_VIDEO_URL` 和 `CHATIMG_VOICE_URL` 在侧栏加入其他工作台的 HTTPS 链接。

扩展通道从当前 ChatEnv `ChatImg` 配置加载，进程环境优先；同时管理员可在工作台内置的「渠道管理」页面统一管理多条 GPT Codex / 官方 OpenAI API Key 渠道与扩展通道，配置原子保存于数据目录 `channels.json`（权限 `0600`，前端不回显密钥），支持即时热生效与零计费 `GET /models` 连通探针。访客仅可使用管理员指定的默认且允许访客的通道做普通文生图，手动选渠道、使用官方 API Key、改图与渠道管理均仅限管理员。只需配置所用通道。

| 模型 | 配置 |
| --- | --- |
| `gpt-image-2-low` 等 | OpenAI 配置中的 `OPENAI_API_KEY` 和 `OPENAI_API_BASE`。可用 `CHATIMG_OPENAI_PROFILE` 指定 Web 的 OpenAI 配置，`CHATIMG_OPENAI_API_MODE=responses` 切换到 Responses |
| `kling-image-4.0` | `CHATIMG_KLING_API_KEY`，使用[可灵国内开发者 API](https://klingai.com/document-api/api/image/4-0/image-generation)，单张 2K，需独立 API 权限和额度 |
| `ark:doubao-seedream-5-0-260128` 等 | `CHATIMG_ARK_API_KEY` |
| `dashscope:qwen-image-3.0`、`dashscope:wan2.7-image` 等 | `CHATIMG_DASHSCOPE_API_KEY` |
| `local:qwen-image` | `CHATIMG_QWEN_DIR` 指向离线文生图权重，`CHATIMG_QWEN_EDIT_DIR` 指向离线编辑权重。两者使用含 `model_index.json` 的 Diffusers 绝对目录。仅配置编辑模型时必须提供参考图。需在 CUDA 主机预装 torch、diffusers、transformers 和 accelerate |

```bash
chatimg gen "清晨的雪山" --model kling-image-4.0 --size 16:9 -o mountain.png -I
chatimg gen "将光线改成黄昏" --model gpt-image-2-medium --reference input.jpg -o dusk.png -I
```

`--reference` 接受单张静态 PNG、JPEG 或 WebP，最大 2 MiB、1000 万像素。Web 改图和扩展通道仅管理员可用，每人每天合计最多提交 12 次，按 UTC 计日。设置 `CHATIMG_STUDIO_LIMIT` 可调整，设为 0 停用。上游失败仍计入提交次数。此限制不适用于 CLI 和普通 GPT 文生图。

从 ChatSite Image 迁移时使用 `chatimg serve --profile web` 读取已有名为 `web` 的 ChatSiteImage 配置，保留 ChatLogin 会话、历史、原图链接及访客 GPT 文生图权限。访客图片持链接可读，新登录作品须通过所属账号访问。独立部署无需安装 ChatSite。

## 安装

开发安装：

```bash
pip install -e ".[dev]"
```

通义万相 SDK 可选依赖：

```bash
pip install -e ".[images]"
```

## 反向代理与请求隔离

`openai` / `crs` 始终使用所选 ChatEnv profile 的 `OPENAI_API_BASE`。OpenAI/CRS、Codex OAuth/资源请求及共享图片下载不继承环境或系统 Proxy，不读取环境代理的隐式凭据，也不跟随重定向。目标不可用时返回错误，不自动切换账号、官方地址或 Images/Responses 协议。

```env
OPENAI_API_BASE=https://crs.example.com/openai/v1
```

Codex OAuth 模式另需显式配置认证与业务 Base URL，凭据仍保留在该模式自己的 profile/token store：

```env
OPENAI_OAUTH_BASE_URL=https://auth-relay.example.com
CHATGPT_BACKEND_BASE_URL=https://gpt-relay.example.com/backend-api
```

CRS 调用 Key 与 OAuth access token 不可混用。Responses 只有在完整终态成功且存在最终图片时才返回结果；预览图、失败或截断流不作为成功，也不会自动再生成一张。

## CLI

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

`chatimg --tree` 默认显示参数签名；`chatimg --tree-brief` 保留命令节点和描述，但省略参数签名。两种输出都由 ChatStyle 的共享 Click tree runtime 生成，并以公开 CLI 名 `chatimg` 作为根节点。

生成示例：

```bash
chatimg openai generate "a watercolor fox in the snow" --model gpt-image-2-medium --size 1024x1024 -o fox.png
chatimg codex generate "a watercolor fox in the snow" --profile work --aspect-ratio square -o fox-codex.png
chatimg pollinations generate "a cyberpunk cat" --model flux --width 512 --height 512 -o cat.png
chatimg siliconflow generate "a cute dog" --size 1024x1024 -o dog.png
chatimg huggingface generate "A futuristic city at night" -o city.png
chatimg liblib generate "A cute dog" --model-id liblib-sdxl-model -o dog.png
chatimg tongyi generate "一只赛博朋克猫" --size "1024*1024" -o cat.png
```

### OpenAI-compatible / CRS API-key 生图

`openai` provider 对齐 OpenAI 官方 Images API：`POST {OPENAI_API_BASE}/images/generations`。官方 base 是 `https://api.openai.com/v1`，因此完整官方接口是 `https://api.openai.com/v1/images/generations`。CRS 兼容服务可用自己的带 `/v1` base，例如 `https://crs.example/openai/v1`。

Images 保持兼容默认。若 CRS bridge 通过 `/responses` 返回最终图片，请显式使用 `--api-mode responses`。carrier `--host-model`（默认 `gpt-5.5`，也可来自 `OPENAI_API_MODEL`）与 image `--model` 独立。未指定 `--profile` 时，优先级为显式参数、进程环境、active ChatEnv profile、默认值；指定后只加载该 OpenAI profile，不激活，也不跨账号 fallback，显式参数仍优先。API mode 的顺序为显式参数、进程环境、active ChatImg profile、`images`。此 API-key 路径不读取 OAuth token 文件，也不会自动重试。Responses 会转发 `background`，未知 Python 扩展参数会在 HTTP 前被拒绝。

常用配置字段：

- `OPENAI_API_BASE`：OpenAI-compatible API base，必须包含 `/v1`。
- `OPENAI_API_KEY`：API key；不会 fallback 到 access token。
- `OPENAI_IMAGE_MODEL`：默认 image preset，例如 `gpt-image-2-medium`，会拆成 `model=gpt-image-2` 与 `quality=medium`。

```bash
chatenv use -t oai apple
chatimg openai generate "a small red apple icon" -o apple.png
```

CRS 验收建议分两步：先用同一个 API key 调普通 `/responses` 模型确认 key、账号绑定和模型路由，再调用 Images API。客户端始终只持有 `OPENAI_API_KEY`，不会读取或 fallback 到 OAuth access token。

```bash
chatimg openai generate \
  "A simple orange paper airplane over a pale blue grid, no text" \
  --api-mode responses \
  --profile work \
  --host-model gpt-5.5 \
  --model gpt-image-2-low \
  --quality low \
  --size 1024x1024 \
  -o generated/crs-api-key-image.png
```

### Codex / GPT Image2 实测示例

`codex` provider 走 ChatGPT/Codex OAuth-backed Responses API，请求里的 image tool model 是 `gpt-image-2`。它不是外部 Codex CLI。

`chatimg codex` 现在复用 ChatEnv 的 `OpenAI` profile 和 runtime token-store，不再需要维护单独的 Codex env 文件：

- runtime token-store：`~/.chatarch/tokens/OpenAI/<profile>.json`，包含 access/refresh token 等动态状态，并且优先级最高。
- stable seed：`~/.chatarch/envs/OpenAI/<profile>.env`（`default` profile 使用 active `OpenAI/.env`），只放 OAuth/backend/model seed 或 fallback。
- 常用 seed 字段：`OPENAI_OAUTH_BASE_URL`、`CHATGPT_BACKEND_BASE_URL`、`OPENAI_API_MODEL`、`OPENAI_IMAGE_MODEL`。
- 请求地址默认由 `CHATGPT_BACKEND_BASE_URL` 组合为 `${CHATGPT_BACKEND_BASE_URL}/codex/responses`。
- `openai`/`crs` API-key provider 仍只读取 `OPENAI_API_KEY`，不会 fallback 到 OAuth token。

可以显式指定 OpenAI profile：

```bash
chatimg codex auth-status --profile work
chatimg codex auth-refresh --profile work
chatimg codex generate "a small orange paper airplane" \
  --profile work \
  --host-model gpt-5.5 \
  --image-model gpt-image-2-low \
  -o generated/codex-image.png
```

基础验收图：

```bash
chatimg codex generate \
  "A clean minimal ChatImg acceptance test illustration: a friendly robot holding a small picture frame, modern flat design, white background, no text" \
  --image-model gpt-image-2-low \
  --aspect-ratio square \
  -o generated/chatimg-gpt-image2-basic.png \
  --timeout 300
```

快速排序流程图：

```bash
chatimg codex generate \
  "Create a clean landscape technical design flowchart explaining quicksort. Use this exact example array: [6, 3, 8, 5, 1, 10, 2]. Pick pivot = 5. Partition correctly: left part [3, 1, 2] labeled < pivot, right part [6, 8, 10] labeled > pivot. Include steps: START, base case length <= 1?, pick pivot, partition array, recursively sort left part, recursively sort right part, concatenate sorted-left + pivot + sorted-right, END. Modern vector style, white background, blue/orange accents, arrows, decision diamond, readable simple English labels. Avoid mathematical mistakes." \
  --image-model gpt-image-2-medium \
  --aspect-ratio landscape \
  -o generated/chatimg-gpt-image2-quicksort-flowchart.png \
  --timeout 300
```

## 本地四图菱形拼接

```bash
chatimg collage diamond 1.png 2.png 3.png 4.png -o collage.png
chatimg collage diamond 1.png 2.png 3.png 4.png --tile-height 600 -o large.png
```

四张输入必须是至少 2×2 像素的方图，按参数顺序对应图 1～4；尺寸可不同，不会自动裁成方图。每图按左上、右上、右下、左下切块，分别旋转 -45°、45°、135°、225°并拉伸为菱形。图 1/2 铺第一层，图 3/4 横纵错开半块填入空隙；每行重复首块，并保留边界裁剪。这不是普通四宫格。

默认块高 300、块宽 `int(300 * 1.426)`，输出 **1921×750**；`--tile-height` 支持 2～2000。奇数边长不丢末行/末列，半块偏移保留亚像素精度，避免黑缝。输入透明度只合成一次，最终铺在黑底上，输出 RGB 图片。

纯本地 Pillow 处理，不调用生图 API、不需要 Key/profile，也不写中间图片。`-o` 为必填，支持 PNG/JPEG/WebP；已有输出（包括输入原图）不会被覆盖，请另选文件名。

```python
from chatimg.collage import save_diamond_collage

output = save_diamond_collage(
    ["1.png", "2.png", "3.png", "4.png"], "collage.png", tile_height=300
)
```

`create_diamond_collage(images, tile_height=300)` 接受路径或 Pillow 图片，返回新的 Pillow RGB 图片，不修改输入；`save_diamond_collage` 负责创建输出父目录、保存和返回路径。

## Python API

```python
from chatimg.image import create_generator

generator = create_generator("codex", profile="work")
result = generator.generate("A cute cat astronaut")
```

## 配置

ChatImg 注册了 `chatenv.configs` entry point：

```toml
chatimg = "chatimg.config"
```

支持的主要环境变量：

- `OPENAI_API_BASE`, `OPENAI_API_KEY`, `OPENAI_IMAGE_MODEL`
- `OPENAI_OAUTH_BASE_URL`, `CHATGPT_BACKEND_BASE_URL`, `OPENAI_API_MODEL`, `OPENAI_IMAGE_MODEL` 作为 `OpenAI` profile seed；runtime OAuth tokens 由 `tokens/OpenAI/<profile>.json` 管理
- `POLLINATIONS_API_KEY`, `POLLINATIONS_MODEL_ID`
- `SILICONFLOW_API_KEY`, `SILICONFLOW_MODEL_ID`
- `HUGGINGFACE_HUB_TOKEN`
- `LIBLIB_ACCESS_KEY`, `LIBLIB_SECRET_KEY`, `LIBLIB_MODEL_ID`
- `DASHSCOPE_API_KEY`

## 开发验证

```bash
PYTHONPATH=src python -m pytest -q
PYTHONPATH=src python -m chatimg.image.cli --help
PYTHONPATH=src python -m chatimg.image.cli --tree
PYTHONPATH=src python -m chatimg.image.cli --tree-brief
PYTHONPATH=src python -m chatimg.image.cli codex list-models
python -m build
python -m twine check dist/*
```

## 发布状态

PyPI `ChatImg` 从 `0.1.x` 开始发布功能版本；`0.1.6` 将顶层 CLI tree 迁移到 ChatStyle 共享 runtime，默认树保留参数签名，并新增 `--tree-brief`。
