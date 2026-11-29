# SIPp (GPL-2.0, Debian package), tcpdump and iptables: the softphones, the NAT router and the packet capture of the PBX lab.
# Build:  docker build -t sipclerk-pbx-tools pbx/docker/tools
FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends sip-tester tcpdump iproute2 iptables procps ca-certificates netcat-openbsd \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /scn
CMD ["sleep", "infinity"]
