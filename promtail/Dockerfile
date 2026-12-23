FROM grafana/promtail:3.0.0

COPY --chmod=0644 promtail.yml /etc/promtail/promtail.yml

CMD ["-config.file=/etc/promtail/promtail.yml"]
