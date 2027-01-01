# Freedback LLM

A from-scratch LLM built to power Freedback, which turns vague client feedback into actionable technical tasks. No pretrained weights and no API wrapper. This is the first build of Sujay's own reusable AI and ML infrastructure: his code, his training, his serving, meant to be reused by his other projects, not a wrapper around a third-party LLM API.

Tranche 5 status (Dec 20, 2026). Tranche 4 finished the PyTorch pipeline (config-driven train, eval, generate, serve; checkpoint parity against the NumPy reference), rebalanced the corpus (v3.1, 6,881 rows), and added schema-constrained decoding, but the 97,211,136 parameter dev config could only be pipeline-proved in this VM (60 steps, best seed held-out loss 9.5436, still near random): this VM is CPU-only and throttled, and real dev-config training needs a GPU. Tranche 5 is the preparation for that run: gpu-bundle/ is a self-contained package (training and eval code, corpus v3.1, the dev tokenizer, configs, requirements) whose run_training.py adds CUDA device selection, fp16 mixed precision, periodic resume checkpoints, and resume to the tranche 4 training discipline, with run_eval.py carrying the full eval suite and run_all.py chaining them and zipping the results. freedback_tranche5_colab.ipynb launches it on a free Colab T4 in one run of a cell; the bundle README is the launch card, with the Kaggle variant and the paid rented-GPU fallback (which needs Sujay's budget approval) noted. The bundle was verified locally without a GPU from a clean copy outside the repo: pool and initial losses matched tranche 4 exactly, training, resume, eval, and packaging all ran end to end, and the repo's own loader reads the bundle's checkpoints. No GPU training has run yet, and the Colab sign-in is Sujay's step. A LangChain adapter points LangChain at this service and nothing else, and LangSmith tracing hooks exist behind flags, default off, with no key handled by this code; the bundle eval can log a LangSmith experiment when a key is provided at runtime. It is not a useful production model yet, and production_ready stays false. Read BUILD_REPORT.md for the verified numbers.

The stack is byte-level BPE, a decoder-only transformer with RMSNorm, RoPE, causal attention and SwiGLU, AdamW training with checkpointing and resume, held-out evals, a rubric quality eval, schema-constrained decoding, and a stdlib HTTP service. Backends: the original NumPy autograd engine (reference implementation, gradient tests) and the PyTorch backend in pytorch_port/ (CPU torch 2.16.0+cpu in .venv-torch), which is the path to the larger configs. No GPU is available in this VM.

Run the tests with PYTHONPATH=src python3 -m unittest discover -s tests -v

Train the smoke config with PYTHONPATH=src python3 scripts/train.py --config configs/smoke.json --data data/seed_sft.jsonl --out artifacts/smoke

Evaluate with PYTHONPATH=src python3 scripts/evaluate.py --checkpoint artifacts/smoke --data data/seed_sft.jsonl

Verify the checkpoint and service end to end with PYTHONPATH=src python3 scripts/verify.py --checkpoint artifacts/smoke --data data/seed_sft.jsonl --out artifacts/smoke/verification.json

Generate the synthetic set with PYTHONPATH=src python3 scripts/generate_synthetic.py --count 4000 --heldout 400 --out data/synthetic_v2.jsonl

Train tranche 2 with PYTHONPATH=src python3 scripts/train_tranche2.py --config configs/tranche2.json --out artifacts/tranche2 --time-budget-seconds 3000

Evaluate tranche 2 with PYTHONPATH=src python3 scripts/evaluate.py --checkpoint artifacts/tranche2 --data data/seed_sft.jsonl --max-new-tokens 192

Generate the tranche 3 corpus with PYTHONPATH=src python3 scripts/generate_corpus_v3.py

Train tranche 3 with PYTHONPATH=src python3 scripts/train_tranche3.py --config configs/tranche3.json --out artifacts/tranche3 --time-budget-seconds 3600

Evaluate the tranche 3 best checkpoint with PYTHONPATH=src python3 scripts/evaluate.py --checkpoint artifacts/tranche3/best --data data/seed_sft.jsonl --max-new-tokens 192

Score quality with PYTHONPATH=src python3 scripts/evaluate_quality.py --checkpoint artifacts/tranche3/best --out-prefix artifacts/tranche3/quality_review

Serve with PYTHONPATH=src python3 scripts/serve.py --checkpoint artifacts/smoke --port 8080

Rebalance the corpus with python3 scripts/rebalance_corpus.py (writes data/corpus_v31.jsonl and data/corpus_v31_dev.jsonl)

Train on the PyTorch backend with .venv-torch/bin/python pytorch_port/train_torch.py --config configs/tranche4_smoke_torch.json --tokenizer artifacts/tranche3/best/tokenizer.json --out artifacts/tranche4/smoke_torch

Evaluate a torch checkpoint with .venv-torch/bin/python pytorch_port/evaluate_torch.py --checkpoint artifacts/tranche4/smoke_torch/best --out artifacts/tranche4/smoke_torch/eval.json

Verify a torch checkpoint through the HTTP service with .venv-torch/bin/python pytorch_port/verify_torch.py --checkpoint artifacts/tranche4/smoke_torch/best --out artifacts/tranche4/smoke_torch/verification.json

Check NumPy to torch weight parity with .venv-torch/bin/python pytorch_port/parity_check.py

Train the dev config on a GPU with the tranche 5 bundle: open gpu-bundle/freedback_tranche5_colab.ipynb in Colab, or on any GPU box run python3 gpu-bundle/run_all.py (see gpu-bundle/README.md for the launch card)

LangChain and LangSmith: integrations/langchain/freedback_langchain.py is a LangChain chat model backed only by this service, and integrations/langchain/tracing.py holds the LangSmith hooks (default off; enabled only when LANGSMITH_TRACING is on and LANGSMITH_API_KEY is present in the environment). Config lives in .env.example: LANGSMITH_ENDPOINT https://aws.api.smith.langchain.com, LANGSMITH_AGENT_ID freedback, LANGSMITH_AGENT_ENVIRONMENT local. Their tests run in the venv: PYTHONPATH=src .venv-torch/bin/python -m unittest tests.test_langchain_adapter tests.test_encode_fast tests.test_torch_port

GET /health reports the checkpoint status truthfully, including production_ready false. POST /v1/translate takes feedback, optional project_context, and optional source, and returns the structured task contract only when the real model output validates. If it never validates, the service returns 502. There is no template fallback.
