FROM python:3.12-slim AS decoder
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
WORKDIR /opt/mediaforensics
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* && groupadd -g 10001 mf && useradd -u 10001 -g mf -M mf && mkdir /data && chown mf:mf /data
COPY requirements.txt requirements-production.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY research research
COPY models models
USER 10001:10001
EXPOSE 8001
CMD ["uvicorn","app.decoder_service:app","--host","0.0.0.0","--port","8001","--workers","1","--limit-concurrency","4"]
FROM decoder AS production
USER root
RUN pip install --no-cache-dir -r requirements-production.txt
USER 10001:10001
ENV MF_DB=/data/v2.sqlite
EXPOSE 8000
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--workers","1","--limit-concurrency","32"]
