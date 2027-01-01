# Reverse proxy and client address trust

The studio PIN is throttled per client address. `request.remote_addr` is that
address, and it is the socket peer unless the deployment says otherwise. This
document is the rule for what "otherwise" means.

## Default: no header is trusted

`TRUSTED_PROXY_HOPS` defaults to `0`. `ProxyFix` then leaves `remote_addr`
alone, so a client that sends `X-Forwarded-For: 1.2.3.4` changes nothing: the
counter for its real peer address keeps rising. Tests in
`tests/test_proxy_trust.py` pin this behaviour.

`X-Forwarded-Proto` and `X-Forwarded-Host` are always trusted one hop deep,
because Tailscale Serve and the container reverse proxy set them and the app
needs them for URL generation and the secure-cookie decision. They cannot be
used to bypass the throttle.

## Tailscale Serve (the supported local deployment)

Tailscale Serve terminates TLS and forwards to the container over the tailnet.
It does not append a client-controlled `X-Forwarded-For`, so keep
`TRUSTED_PROXY_HOPS=0`. Every request arrives from the same tailnet peer and
shares one throttle window; that is acceptable for a single-owner studio and is
the safest choice, because the header cannot be forged.

## nginx or Caddy in front of the container

Only enable header trust when the proxy **overwrites** the header, so a client
cannot prepend its own value:

```nginx
location / {
    proxy_pass http://taleforge:5000;
    proxy_set_header X-Forwarded-For $remote_addr;   # overwrite, never append
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host $host;
}
```

Then set `TRUSTED_PROXY_HOPS=1`. With two proxies (CDN then nginx), the CDN must
also overwrite the header, and `TRUSTED_PROXY_HOPS` becomes `2`.

Never set `TRUSTED_PROXY_HOPS` above the number of proxies you control. Each
extra hop lets a client choose one more field of the address, which is the same
as letting it choose its own throttle bucket.

## Throttle storage

`LOGIN_THROTTLE_REDIS_URL` (or the app's Redis URL) keeps the window shared
across gunicorn workers and restarts. Without Redis the throttle degrades to
process memory and logs a warning: the limit still applies, but it is per
worker. Run one worker, or Redis, for a limit that cannot be multiplied by the
worker count.

## Verifying a deployment

```bash
# The header must not change the bucket: five failures, then 429, regardless.
for ip in 1.1.1.1 2.2.2.2 3.3.3.3; do
  curl -s -o /dev/null -w '%{http_code} ' -H "X-Forwarded-For: $ip" \
    -d 'pin=00000000' https://<host>/studio/login
done
```
