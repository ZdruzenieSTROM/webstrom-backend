FROM python:3.15-trixie AS static-files-builder

RUN apt-get update \
    && apt-get install -y --no-install-recommends libmagic1t64 libpq5 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY Pipfile /app
COPY Pipfile.lock /app

RUN pip install pipenv
RUN pipenv sync --dev --system

COPY . /app

RUN python manage.py collectstatic --no-input

FROM nginx:1.28

COPY --from=static-files-builder /app/static /usr/share/nginx/html
