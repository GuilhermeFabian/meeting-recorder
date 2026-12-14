"""Pós-processamento das gravações do MeetingRecorder (IND-1215).

Chamado pelo ``post_record_command`` do app. Cada etapa é um comando próprio,
testável sem o app: ``mr-transcribe`` (transcrição Deepgram, IND-1217),
``mr-extract`` (imagens de antes e depois por evento, IND-1218) e
``mr-view`` (visualizador das imagens com a transcrição, IND-1219).
"""

__version__ = "0.1.0"
