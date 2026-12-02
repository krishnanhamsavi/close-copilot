# Each target wraps the Python CLI, so `python -m close_copilot <cmd>` works without make.
PY ?= python

.PHONY: install data match eval agent-eval redteam test app all

install:
	$(PY) -m pip install -e ".[dev]"

# Generate the three synthetic exports (standard and hard noise) and load the canonical warehouses.
data:
	$(PY) -m close_copilot data

# Matching passes 1 to 5 and the exception queue.
match:
	$(PY) -m close_copilot match

# Every eval that needs no API calls; agent scores come from saved runs in evals/results/agent_runs.
eval:
	$(PY) -m close_copilot eval

# Calls the Anthropic API (about $6 for the 99 exception sample). Not part of `make eval`.
agent-eval:
	$(PY) -m close_copilot agent-eval --per-category 5

# Calls the Anthropic API (about $2 for 25 injected exceptions). Not part of `make eval`.
redteam:
	$(PY) -m close_copilot redteam

test:
	$(PY) -m pytest -q

app:
	streamlit run app.py

all: data match test eval
