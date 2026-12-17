# Models

[← README](../README.md)

ASPIRE runs on both open-weight and commercial models. Models are chosen per
stage through named profiles (see [configuration](configuration.md)); every
provider is reached through LiteLLM with an Anthropic or OpenAI-compatible
API.

## Providers

| Provider | Models | Use |
|---|---|---|
| Anthropic API | Claude | Supported from Phase 1; reference for quality |
| CERN AI Gateway | Several open-weight models; OpenAI-compatible with tool calling | Main shared option; suitability for code not yet known |
| Local (Mac) | Open-weight, starting with NVIDIA Nemotron | Development and the harness bake-off |

## Local machines

| Machine | Memory | Nemotron to try |
|---|---|---|
| MacBook Pro M5 | 32 GB | Nemotron 3 Nano 30B-A3B at 4-bit; smaller variants if other apps run |
| Mac Studio M4 Max | 64 GB | 30B-A3B at 6–8-bit with long context; larger mixture-of-experts models at 4-bit |

The local server must offer an OpenAI-compatible API with **tool calling**,
which coding agents depend on (LM Studio, Ollama, mlx-lm and llama.cpp
provide this, with varying quality per model).

## Default per stage

| Stage | Default | Reason |
|---|---|---|
| route | none | Deterministic |
| triage, reporter, scorers | Open-weight | Short, well-defined tasks |
| builder | Strongest available | Where quality pays off first |
| reviewer | Different family from the builder | Independence (D9) |

## Approach

1. The harness bake-off ([frameworks](frameworks.md)) compares a local
   Nemotron model with Claude on the same pilot tasks.
2. The same tasks test the CERN AI Gateway models as soon as we have access.
3. A fallback provider is always configured (a usage limit can stop one
   mid-run). The fallback must keep the same `dataPolicy` and reviewer
   independence.
4. Every run records tokens and cost per stage; paid models are used where
   the numbers justify them. From Phase 6, benchmarks decide per stage.

What each provider may receive is set in [data protection](data-protection.md).
Open points are listed in [decisions](decisions.md).
