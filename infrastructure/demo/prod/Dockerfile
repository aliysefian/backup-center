# TEST-ONLY simulated production server: sshd + PostgreSQL 16 + media + existing backups.
# Never use this image, its keys or its credentials outside the demo.
FROM postgres:16-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends openssh-server rsync procps python3 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /run/sshd /demo \
 && useradd -m -s /bin/bash backup-reader && usermod -p '*' backup-reader \
 && mkdir -p /var/www/application/media /var/backups/application /home/backup-reader/.ssh \
 && chmod 700 /home/backup-reader/.ssh && chown backup-reader /home/backup-reader/.ssh
COPY sshd_config /etc/ssh/sshd_config
COPY seed.sh seed.sql entrypoint.sh gen_media.py /demo/
RUN chmod +x /demo/*.sh
EXPOSE 22
ENTRYPOINT ["/demo/entrypoint.sh"]
# demo helpers: consistency hooks + webhook sink used by the integration tests
COPY hooks/demo-freeze hooks/demo-unfreeze /usr/local/bin/
COPY webhook_sink.py /demo/webhook_sink.py
RUN chmod 755 /usr/local/bin/demo-freeze /usr/local/bin/demo-unfreeze
