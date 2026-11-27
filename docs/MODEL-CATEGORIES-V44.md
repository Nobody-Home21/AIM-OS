# AIM OS v44 model categories: Pentest and Unrestricted

AIM OS v44 adds two first-class categories to the existing Control Center model discovery surface.

## Pentest

Pentest is selected only from explicit model/repository metadata associated with penetration testing and information security. Signals include normalized variants of:

- pentest / pen-test / penetration testing
- hacking / ethical hacking
- infosec / information security
- cybersecurity / cybersec / cyber
- offensive security / offsec
- red-team / red team / redteam
- CTF / capture-the-flag
- exploit / exploitation
- vulnerability / vuln
- security research

The classifier is additive: a security-focused coding or reasoning model can appear in Pentest and Coding/Reasoning at the same time.

## Unrestricted

Unrestricted is selected only from explicit model/repository metadata indicating reduced or removed refusal/safety tuning. Signals include normalized variants of:

- uncensored
- unfiltered
- unrestricted / unhinged
- unbound / unrestrained / unaligned
- abliterated / abliteration
- heretic
- decensored
- no-refusal / refusal-free / anti-refusal
- no-guardrails
- jailbreak

A model can be both Unrestricted and another capability category, including Pentest.

## Discovery behavior

Hugging Face and Ollama both use bounded category-specific discovery hints so vocabulary differences do not hide specialist models behind a generic popularity window. Explicit user search text still takes precedence.

Category matching is only candidate discovery. Every candidate then passes the same existing AIM OS admission path:

1. coordinator storage capacity;
2. healthy worker participation;
3. RAM and VRAM fit;
4. CPU-friendly/GPU-accelerated selector if active;
5. secure multi-worker sharding eligibility when required;
6. minimum estimated throughput;
7. quantization/variant fit and headroom ranking.

Auto Optimize receives the selected category unchanged and chooses only from the already-compatible result set. No category bypasses hardware or runtime admission.
