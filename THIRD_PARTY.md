# Third party

## whatsapp-mcp-server
- Source: https://github.com/HalemoGPA/whatsapp-mcp-server
- Pinned commit: 1e48277380039d791e9575a963b2b70743c6c7f9
- Location: third_party/whatsapp-mcp-server (git submodule)
- Licence: MIT (copyright Luke Harries; Abdulhaleem Osama). Text: third_party/LICENSE-whatsapp-mcp-server
  (also inside the submodule as LICENSE).

## Voice transcription (zevbot/voice.py, bench/voice_bench.py): weights and packages
Nothing below is vendored in Git. Weights live in the state folder (`zevbot-state/bench/voice/models`), downloaded once,
on purpose, from the model owner's Hugging Face page; the bot never downloads at run time.
- faster-whisper large-v3-turbo, CTranslate2 conversion `deepdml/faster-whisper-large-v3-turbo-ct2`
  (https://huggingface.co/deepdml/faster-whisper-large-v3-turbo-ct2). Licence: MIT (conversion of OpenAI Whisper large-v3-turbo, MIT).
- Systran faster-whisper `small` (`Systran/faster-whisper-small`) and `large-v3` (`Systran/faster-whisper-large-v3`): MIT.
- Benched only, not used by the bot: `dev-ahmedhany/whisper-large-v3-turbo-arabic-ft-ct2-int8` (Apache-2.0); Qwen3-ASR 0.6B / 1.7B
  (Apache-2.0, downloaded, not benched).
- Python packages: faster-whisper (MIT), ctranslate2 (MIT), PyAV (BSD-3), nvidia-ml-py / pynvml (BSD-3; reads free GPU memory
  for the headroom guard), numpy (BSD-3), scipy (BSD-3). The ffmpeg binary (dynaudnorm, LGPL/GPL build chosen by the installer)
  is called as an external program, not bundled.
- RNNoise model `sh.rnnn` from github.com/GregorR/rnnoise-models (BSD-style), used in the bench only (it hurt accuracy and is not used).

## Voice bench test data (bench/voice_bench.py; downloaded to zevbot-state, never committed)
- Google FLEURS (en_us, ar_eg): CC-BY-4.0.
- UBC-NLP Casablanca, UAE subset (Gulf Arabic): CC-BY-NC-ND-4.0, used for private evaluation only (no redistribution, no derived data kept).
- DEMAND noise (TCAR): CC-BY-4.0 (Zenodo 1227121). Babble noise is mixed from FLEURS clips.
- Common Voice and MUSAN were not used (login-gated / too large).
