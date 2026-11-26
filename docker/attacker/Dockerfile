FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl wget dnsutils iproute2 iputils-ping \
        netcat-openbsd nmap tcpdump traceroute openssl openssh-client \
        socat jq python3 python3-requests \
    && rm -rf /var/lib/apt/lists/*

CMD ["sleep", "infinity"]
