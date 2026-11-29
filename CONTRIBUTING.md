# Contributing

Thanks for helping. Keep changes small and focused.

- **Open an issue first** for anything bigger than a bug fix, so we can agree on the approach.
- **Tests:** add or update a test with every change. Run the ones you touched, for example
  `python -m unittest tests.test_setup_wizard`, and the whole suite before a pull request:
  `python -m unittest discover -s tests -t .`
- **Standard library first.** The bot has no required third-party Python packages; please do not add one without a reason.
- **Modules stay optional and off by default.** A new module needs a switch in `config.example.json`, a guide in `docs/` and
  a test that shows it does nothing while off.
- **Safety gates are not negotiable:** the allow-list, pacing, caps, kill switch and dry-run default must keep working.
- **Never commit real data:** phone numbers, tokens, passwords, mail, company files or a `config.local.json`. Use made-up
  numbers such as `15550001111`.
- Describe what changed and how you checked it in the pull request.

By contributing you agree that your work is released under the [MIT licence](LICENSE).
