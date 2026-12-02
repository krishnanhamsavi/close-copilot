"""Config loading and project paths."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


@lru_cache
def settings() -> dict:
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


@lru_cache
def dataset_config(dataset: str) -> dict:
    with open(ROOT / "configs" / f"{dataset}.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def path(key: str) -> Path:
    p = ROOT / settings()["paths"][key]
    return p


def _key(dataset: str, difficulty: str) -> str:
    return dataset if difficulty == "standard" else f"{dataset}__{difficulty}"


def raw_dir(dataset: str, difficulty: str = "standard") -> Path:
    return path("raw") / _key(dataset, difficulty)


def warehouse_path(dataset: str, difficulty: str = "standard") -> Path:
    return path("warehouse") / f"{_key(dataset, difficulty)}.duckdb"


def ground_truth_dir(dataset: str, difficulty: str = "standard") -> Path:
    return path("ground_truth") / _key(dataset, difficulty)


def results_dir() -> Path:
    p = path("results")
    p.mkdir(parents=True, exist_ok=True)
    return p
