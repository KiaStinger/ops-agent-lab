FROM grafana/loki:3.0.0

COPY --chmod=0644 loki.yml /etc/loki/loki.yml

CMD ["-config.file=/etc/loki/loki.yml"]
