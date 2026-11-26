"""Subprocess worker that performs genuine PEFT LoRA fine-tuning."""

from __future__ import annotations

import argparse
import json
import os
import time
import traceback
from pathlib import Path
from typing import Any


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def update_status(path: Path, **values: Any) -> None:
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(current, dict):
            current = {}
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        current = {}
    current.update(values)
    current["updated_at"] = time.time()
    atomic_json(path, current)


def render_training_item(tokenizer: Any, sample: dict[str, Any], system_prompt: str, max_length: int) -> dict[str, list[int]]:
    user_text = str(sample["user_text"])
    assistant_text = str(sample["assistant_text"])
    prompt_messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_text},
    ]
    full_messages = [*prompt_messages, {"role": "assistant", "content": assistant_text}]
    try:
        prompt_text = tokenizer.apply_chat_template(
            prompt_messages, tokenize=False, add_generation_prompt=True
        )
        full_text = tokenizer.apply_chat_template(
            full_messages, tokenize=False, add_generation_prompt=False
        )
    except (AttributeError, ValueError, TypeError):
        prompt_text = f"System: {system_prompt}\nUser: {user_text}\nAssistant:"
        full_text = f"{prompt_text} {assistant_text}"
    eos = tokenizer.eos_token or ""
    if eos and not full_text.endswith(eos):
        full_text += eos
    prompt_ids = tokenizer(prompt_text, add_special_tokens=True, truncation=True, max_length=max_length)[
        "input_ids"
    ]
    input_ids = tokenizer(full_text, add_special_tokens=True, truncation=True, max_length=max_length)[
        "input_ids"
    ]
    if len(input_ids) <= len(prompt_ids):
        raise ValueError("assistant response was truncated completely; increase max_length")
    labels = [-100] * min(len(prompt_ids), len(input_ids)) + input_ids[len(prompt_ids) :]
    return {"input_ids": input_ids, "attention_mask": [1] * len(input_ids), "labels": labels}


def run(payload_path: Path, output_dir: Path, status_path: Path, log_file: str) -> None:
    import torch
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
    from torch.nn.utils.rnn import pad_sequence
    from torch.utils.data import Dataset
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
        Trainer,
        TrainingArguments,
    )

    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not payload.get("samples"):
        raise ValueError("training payload has no samples")
    allow_cpu = bool(payload.get("allow_cpu", False))
    if not torch.cuda.is_available() and not allow_cpu:
        raise RuntimeError("CUDA is unavailable; refusing unexpectedly slow CPU training")
    config = payload["config"]
    max_length = int(config["max_length"])
    output_dir.mkdir(parents=True, exist_ok=False)
    update_status(
        status_path,
        status="running",
        pid=os.getpid(),
        started_at=time.time(),
        log_file=log_file,
        phase="loading_tokenizer",
    )
    tokenizer = AutoTokenizer.from_pretrained(str(payload["base_model"]), use_fast=True)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    quantization = str(payload.get("quantization", "none"))
    model_kwargs: dict[str, Any] = {}
    if torch.cuda.is_available():
        model_kwargs["torch_dtype"] = (
            torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        )
    if quantization == "4bit":
        model_kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=model_kwargs.get("torch_dtype", torch.float16),
        )
        model_kwargs["device_map"] = "auto"
    update_status(status_path, phase="loading_model")
    model = AutoModelForCausalLM.from_pretrained(str(payload["base_model"]), **model_kwargs)
    if quantization == "4bit":
        model = prepare_model_for_kbit_training(model)
    model.config.use_cache = False
    model.gradient_checkpointing_enable()
    model = get_peft_model(
        model,
        LoraConfig(
            r=int(config["lora_r"]),
            lora_alpha=int(config["lora_alpha"]),
            lora_dropout=0.05,
            bias="none",
            task_type="CAUSAL_LM",
            target_modules="all-linear",
        ),
    )
    items = [
        render_training_item(tokenizer, sample, str(payload["system_prompt"]), max_length)
        for sample in payload["samples"]
    ]

    class TokenDataset(Dataset):
        def __len__(self) -> int:
            return len(items)

        def __getitem__(self, index: int) -> dict[str, list[int]]:
            return items[index]

    def collate(batch: list[dict[str, list[int]]]) -> dict[str, Any]:
        input_ids = [torch.tensor(item["input_ids"], dtype=torch.long) for item in batch]
        masks = [torch.tensor(item["attention_mask"], dtype=torch.long) for item in batch]
        labels = [torch.tensor(item["labels"], dtype=torch.long) for item in batch]
        return {
            "input_ids": pad_sequence(input_ids, batch_first=True, padding_value=tokenizer.pad_token_id),
            "attention_mask": pad_sequence(masks, batch_first=True, padding_value=0),
            "labels": pad_sequence(labels, batch_first=True, padding_value=-100),
        }

    update_status(status_path, phase="training", sample_count=len(items))
    arguments = TrainingArguments(
        output_dir=str(output_dir / "checkpoints"),
        num_train_epochs=int(config["epochs"]),
        learning_rate=float(config["learning_rate"]),
        per_device_train_batch_size=int(config["batch_size"]),
        gradient_accumulation_steps=1,
        logging_steps=1,
        save_strategy="no",
        report_to=[],
        remove_unused_columns=False,
        fp16=torch.cuda.is_available() and not torch.cuda.is_bf16_supported(),
        bf16=torch.cuda.is_available() and torch.cuda.is_bf16_supported(),
        dataloader_pin_memory=torch.cuda.is_available(),
    )
    trainer = Trainer(
        model=model,
        args=arguments,
        train_dataset=TokenDataset(),
        data_collator=collate,
    )
    result = trainer.train()
    update_status(status_path, phase="saving_adapter")
    model.save_pretrained(str(output_dir), safe_serialization=True)
    tokenizer.save_pretrained(str(output_dir))
    adapter_config = output_dir / "adapter_config.json"
    adapter_weights = output_dir / "adapter_model.safetensors"
    if not adapter_config.is_file() or not adapter_weights.is_file():
        raise RuntimeError("PEFT adapter files were not produced")
    manifest = {
        "format": "peft-lora-adapter",
        "base_model": payload["base_model"],
        "output_model": payload["output_model"],
        "prompt_sha256": payload["prompt_sha256"],
        "sample_count": len(items),
        "config": config,
        "quantization_during_training": quantization,
        "metrics": dict(result.metrics),
        "completed_at": time.time(),
    }
    atomic_json(output_dir / "training_manifest.json", manifest)
    update_status(
        status_path,
        status="completed",
        phase="completed",
        completed_at=time.time(),
        metrics=dict(result.metrics),
        artifact_verified=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--status", type=Path, required=True)
    parser.add_argument("--log-file", required=True)
    arguments = parser.parse_args()
    try:
        run(arguments.payload, arguments.output, arguments.status, arguments.log_file)
        return 0
    except Exception as exc:
        traceback.print_exc()
        update_status(
            arguments.status,
            status="failed",
            phase="failed",
            failed_at=time.time(),
            error_type=type(exc).__name__,
            error=str(exc)[:1000],
            artifact_verified=False,
            log_file=arguments.log_file,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

