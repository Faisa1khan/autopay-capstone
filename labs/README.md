# labs/ — capstone rebuild, layer by layer

The code in `app/` is the shipped slice. It was generated, and it is now the **answer key** for
the rebuild, not the study material. Everything under `labs/` is written by hand, one layer per
session, following `Hermes/Obsidian/Learning/Tracks/AI-Systems-2026/Capstone-Learning-Path.md`.

## Convention

```
labs/
  L1_single_node/
    graph.py        # the layer's implementation
    test_graph.py   # the layer's check (pytest)
  L2_chain/
  ...
```

- One folder per layer, self-contained: its own module and its own test file.
- Run a layer's check from the repo root:
  `.venv/bin/python -m pytest labs/L1_single_node -q`
- A layer is finished when its check passes **and** the layer's "say it back" questions in the
  learning path are answered without notes.
- Do not edit `app/` while working on a layer. When a lab layer is clearly better than what
  shipped, promote it in a separate, deliberate commit.
- `docs/INTERVIEW_GUIDE.md` may only be updated once the corresponding layer exists here.

## Layers

| Folder | Layer |
|---|---|
| `L1_single_node/` | One node end to end: state schema, `StateGraph`, `START`/`END`, `invoke` |
| `L2_chain/` | Chained nodes, state merging, reducers |
| `L3_routing/` | Conditional edges and routers |
| `L4_tools/` | Deterministic domain tools + Pydantic v2 + boundary tests |
| `L5_checkpoints/` | Checkpointer and threads |
| `L6_hitl/` | `interrupt()` + `Command(resume=...)` |
| `L7_llm/` | Real LLM node: structured output, retries, invariants |
| `L8_persistence_stream/` | `SqliteSaver` persistence + streaming |
| `L9_evals/` | Evals incl. the adversarial numeric case |
