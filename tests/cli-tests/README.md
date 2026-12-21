# CLI Tests

Real CLI tests live here.

The image workbench adds three entries to the registered CLI tree. Run
`chatimg channels` without network access, then use a mocked provider to verify
`chatimg gen "prompt" --model kling-image-4.0 --size 1:1 --reference input.png -o out.png -I`.
Existing files, invalid references and unconfigured channels must fail before dispatch.
The optional `chatimg serve` web extra is covered by `tests/test_workbench.py`.
