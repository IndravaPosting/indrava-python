# Contributing

Issues and pull requests are welcome.

- The operation methods are generated: do not edit them by hand. Edit `scripts/generate.py` and the OpenAPI file, then re-run the script.
- Run the tests before opening a pull request: `python -m pytest`. Tests mock HTTP and never call the real API.
- Keep the change small and say why it is needed.
