"""Pós-processamento das gravações do MeetingRecorder (IND-1215).

Chamado pelo ``post_record_command`` do app. Cada etapa é um comando próprio,
testável sem o app: ``mr-transcribe`` (transcrição Deepgram, IND-1217) e
``mr-extract`` (imagens de antes e depois por evento, IND-1218).
"""

__version__ = "0.1.0"
