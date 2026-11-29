# Asterisk 22 (an LTS line), built from the official source tarball with a pinned checksum.
# Build:  docker build -t sipclerk-pbx-asterisk pbx/docker/asterisk
FROM debian:bookworm-slim AS build
ARG ASTERISK_VERSION=22.12.0
ARG ASTERISK_SHA256=f8b2ba98aac6c4ff3376bc0a2868bea6ed577ca684efb7ec739ae6e8ce6e35e2
ARG SOUNDS_SHA256=83ec602fb1f2cb06a5194a95f855b84bae35d49d5bdb6fbd9274d5d1a5d16b0e
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential ca-certificates wget bzip2 patch python3 pkg-config xmlstarlet \
      libssl-dev libxml2-dev libncurses-dev uuid-dev libsqlite3-dev libedit-dev libjansson-dev \
      libxslt1-dev zlib1g-dev libcurl4-openssl-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /usr/src
RUN wget -q https://downloads.asterisk.org/pub/telephony/asterisk/asterisk-${ASTERISK_VERSION}.tar.gz \
 && echo "${ASTERISK_SHA256}  asterisk-${ASTERISK_VERSION}.tar.gz" | sha256sum -c - \
 && tar xzf asterisk-${ASTERISK_VERSION}.tar.gz
WORKDIR /usr/src/asterisk-${ASTERISK_VERSION}
RUN ./configure --with-pjproject-bundled --with-jansson-bundled --without-x11 --without-gtk2 \
 && make menuselect.makeopts \
 && menuselect/menuselect --disable BUILD_NATIVE \
      --disable-category MENUSELECT_CORE_SOUNDS --disable-category MENUSELECT_MOH --disable-category MENUSELECT_EXTRA_SOUNDS \
      menuselect.makeopts \
 && make -j"$(nproc)" \
 && make install DESTDIR=/stage \
 && make samples DESTDIR=/stage
RUN mkdir -p /stage/var/lib/asterisk/sounds/en && cd /stage/var/lib/asterisk/sounds/en \
 && wget -q -O s.tgz https://downloads.asterisk.org/pub/telephony/sounds/asterisk-core-sounds-en-ulaw-current.tar.gz \
 && echo "${SOUNDS_SHA256}  s.tgz" | sha256sum -c - && tar xzf s.tgz && rm s.tgz
RUN rm -rf /stage/var/run /stage/var/lock

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      libssl3 libxml2 libncurses6 libuuid1 libsqlite3-0 libedit2 libxslt1.1 zlib1g libcurl4 \
      msmtp-mta ca-certificates tcpdump iproute2 iptables procps netcat-openbsd sox libsox-fmt-all \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --home-dir /var/lib/asterisk --shell /usr/sbin/nologin asterisk
COPY --from=build /stage/ /
RUN ldconfig \
 && mkdir -p /var/spool/asterisk/monitor /var/spool/asterisk/voicemail /var/log/asterisk /run/asterisk /var/lib/asterisk /etc/asterisk \
 && chown -R asterisk:asterisk /var/spool/asterisk /var/log/asterisk /run/asterisk /var/lib/asterisk
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0755 /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
