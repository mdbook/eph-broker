# Security policy

## Report a security hole

Please don't open a public issue or pull request for a security hole. Use GitHub's private form instead:
[report a vulnerability](https://github.com/mdbook/eph-broker/security/advisories/new). Only the maintainers can read
what you send there.

If the form isn't available, open an issue that only asks for a private contact. Leave out what you found.

It helps to include:

- the version (the `VERSION` file) or commit you run;
- what an attacker can do, and what access they need first;
- steps to reproduce it, with made-up hosts, tokens and names.

Never send a real token, password or private log. If one leaked while you were testing, revoke it first.

## Which versions get fixes

Fixes go into the latest version on the default branch. There are no maintained older releases.

## What the broker does and doesn't protect

[docs/security.md](docs/security.md) describes the security model, including its known limits. A way around something
it says is protected is a hole, so please report it.
