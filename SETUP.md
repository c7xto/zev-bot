# Setup

- Python 3.10 or newer.
- Get the upstream foundation: git submodule update --init --recursive
- Run tests: python -m unittest discover -s tests -t .
- The demo uses only fixtures/synthetic/. No secrets, keys or accounts are needed.
- Copy config.example.json to an untracked config.json to experiment; keep real paths outside the repo.
