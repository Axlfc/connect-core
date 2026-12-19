# Cognito Live AXERA — R1 host pilot

Optional, standalone host-side client for a pre-existing, privately forwarded
AXLLM OpenAI-compatible endpoint. Python 3.10+ and its standard library only.
This pilot does not alter the Cognito backend, worker, router, Docker services,
or model registry. It does not collect desktop frames automatically, perform
GUI actions, or expose a new HTTP listener.

## Prerequisites

Start the supported AXERA model runtime and establish a trusted local forward
on the host where the client runs. The client uses only `127.0.0.1:18765` by
default; it does not follow redirects or use environment HTTP proxies. Do not
bind an unprotected inference endpoint publicly. The model identifier is
`AXERA-TECH/Qwen3.5-2B` for this pilot. Run one request at a time; the tested
runtime reports max concurrency 1. Do not launch a second model instance for a
smoke test if one is already serving requests.

## Validation

From this directory (fish or POSIX shell):

```sh
python3 -B -m unittest -v
curl -fsS --max-time 5 http://127.0.0.1:18765/health
```

Proceed only when both commands succeed. If the endpoint is temporary and has
expired, inspect the server and tunnel before proceeding. Generate a synthetic
image (the generator refuses to overwrite an existing output file):

```sh
python3 -B make_vision_fixture.py
```

Run text and vision tests sequentially. A GNU `timeout` outer process deadline
also protects against a slow stream that does not complete an SSE line.

```sh
timeout 70s python3 -B cognito_live_axera.py --prompt 'What is 2+2? Reply with only the digit.'
timeout 70s python3 -B cognito_live_axera.py --image vision-fixture.png --prompt 'Give the shape and color on the left and on the right, briefly.' --live
```

Expected text: `4`. Expected image contents: orange circle at left, purple square
at right. Compare the actual visual response manually: correct SSE completion
alone does not prove correct vision.

## Transport contract and limitations

- Sends one explicit text or image request per invocation; no retry or capture.
- PNG/JPEG signature checks and a 4 MiB limit, not full image validation.
- Requires HTTP 200, event-stream content type, valid deltas and `[DONE]`.
- Filters `<think>...</think>` across SSE deltas and ignores reasoning fields.
- Rejects explicitly abnormal finish reasons and empty or incomplete responses.
  AXLLM may omit a final finish reason, so `[DONE]` is transport completion only.
- Default CLI prints the validated visible answer only after success. `--live`
  prints visible deltas as they arrive, so partial output may remain on error.
  Check exit status and stderr metrics before consuming output programmatically.
  Never trigger actions on an incomplete or unvalidated response.
- Socket inactivity timeout and per-line deadline are not an unconditional
  process deadline; use the outer `timeout` above.
- No model/action router changes. Integration with the host worker or a private
  Unix-socket transport and a bounded single-worker queue remains a future step.
  The Docker backend's loopback is not the host's loopback.

The local regression suite uses a simulated loopback HTTP endpoint. Physical
AXERA validation of this exact client is separate from the unit tests.
