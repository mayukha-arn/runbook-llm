FROM python:3.12.15-slim-bookworm
RUN useradd --create-home --uid 10001 app
WORKDIR /srv
COPY requirements.txt /srv/requirements.txt
RUN pip install --no-cache-dir -r /srv/requirements.txt
COPY tools/mock_llm/app.py /srv/app.py
USER app
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
