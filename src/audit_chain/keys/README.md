# AION audit public key

Put here **only** the public key of AION's audit key pair, named
`aion_audit_key.pub` (OpenSSH format, RSA ≥ 3072 bits). It is shipped with the
code and seals the genesis key of every installation's audit chain
(`src/audit_chain/sealing.py`). The private key never goes in this repository.

Generate the pair (once, on a trusted machine):

    ssh-keygen -t rsa -b 4096 -C "AION audit chain" -f aion_audit_key

Then copy `aion_audit_key.pub` here. `.gitignore` in this folder ignores any
other file, so a private key cannot be committed by mistake.

Fingerprint shown in admin-ui (Registro attività): `ssh-keygen -lf aion_audit_key.pub`.
See docs/security/audit-chain.md.
