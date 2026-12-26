# Certificates for tests

Everything here was made for the tests and vouches for nothing. No certificate here is
used outside them, and none is of a real machine or organisation.

| File | What it is |
| --- | --- |
| `test_only_certificate.pem`, `test_only_key.pem`, `test_only_key_with_password.pem` | a certificate that signs itself, for 127.0.0.1 and localhost, with its key, and the same key behind a password: the workbench's own HTTPS |
| `test_only_authority.pem` | a made-up certificate authority. Its key was thrown away after the certificates below were issued, so nothing more can be issued in its name |
| `test_only_other_authority.pem` | a second made-up authority, which issued nothing |
| `test_only_served.pem`, `test_only_served_key.pem` | a certificate the authority issued for 127.0.0.1 and localhost, and its key: a model server that answers over HTTPS |
| `test_only_served_elsewhere.pem` | the same key, issued for another address |
| `test_only_served_expired.pem`, `test_only_served_not_yet.pem` | the same key and names, with dates that have passed and dates that lie a century ahead |

A test that needs another certificate makes a new authority with OpenSSL and replaces the
files it issued; the dates of the certificates in use run to the year 2126.
