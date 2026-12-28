# GWAR client CA certificates

Public Russian Trusted Root CA and Russian Trusted Sub CA certificates from the source helper snapshot
ex-ussr-kinship-research 1.46.0. They are loaded into the GWAR client's own SSLContext, with hostname and
certificate verification enabled. The client only accesses HTTPS gwar.mil.ru and refuses cross-origin redirects.
System trust is unchanged; certificates are never downloaded by the application.

Published certificate distribution endpoints (PEM despite `.crt` extension):

- http://nuc-cdp.digital.gov.ru/cdp/rootca_ssl_rsa2022.crt
- http://nuc-cdp.digital.gov.ru/cdp/subca_ssl_rsa2024.crt

On 2026-12-28 the DER certificate bytes matched the bundled copies. DER SHA-256:

- Root: `d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31`
- Sub: `2155785036c900dbb5f1bb2a1569c80c55595bd6bf94867a29bbddbc7d88a3f2`

Root valid until 2032-02-27; Sub until 2029-07-19. TLS validates the whole actual server chain at request time.
If the chain or source changes, stop and check its published certificates; do not disable verification.
These are public certificates; no private keys or authentication cookies are distributed.
