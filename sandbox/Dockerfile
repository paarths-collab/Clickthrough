FROM mcr.microsoft.com/playwright/python:v1.58.0-noble
RUN pip install --no-cache-dir playwright==1.58.0
COPY scripts/ct_quick.py /opt/clickthrough/ct_quick.py
COPY scripts/vendor/ /opt/clickthrough/vendor/
USER pwuser
WORKDIR /project
