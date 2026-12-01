FROM python:3.11-slim

WORKDIR /app

# iputils-ping so the admin "test the server" tool can actually ping a host.
RUN apt-get update && apt-get install -y --no-install-recommends iputils-ping \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . /app

# The app gets its own user and one folder it may write to: its log.
RUN useradd --system --no-create-home notesapp \
    && mkdir -p /var/log/notesapp \
    && touch /var/log/notesapp/app.log \
    && chown -R notesapp:notesapp /var/log/notesapp \
    && chmod 0750 /var/log/notesapp \
    && chmod 0640 /var/log/notesapp/app.log

# Mount points of the two key volumes (Class 3 and Class 4): only the app user may open them.
RUN mkdir -p /run/notesapp-secrets /run/notesapp-export \
    && chown notesapp:notesapp /run/notesapp-secrets /run/notesapp-export \
    && chmod 0700 /run/notesapp-secrets /run/notesapp-export

# Everything after this line runs as notesapp, not root.
USER notesapp

EXPOSE 5000

ENTRYPOINT ["python", "runtime.py", "--migrate"]
CMD ["flask", "--app", "app", "run", "--host=0.0.0.0", "--port=5000", "--no-debugger", "--no-reload"]
