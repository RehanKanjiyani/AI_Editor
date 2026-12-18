'''Video/audio analysis used by the editing intelligence (reference style, footage index, critique).

Everything here is CPU-first and uses only FFmpeg/ffprobe, Pillow and the standard library. Optional
extras (faster-whisper for transcription, rapidocr for on-screen text) are detected at runtime and
reported as unavailable when missing; nothing in this package needs a GPU, a cloud service or a
particular AI provider.
FFmpeg is used here ONLY to read/measure media. It never produces an edit.
'''
