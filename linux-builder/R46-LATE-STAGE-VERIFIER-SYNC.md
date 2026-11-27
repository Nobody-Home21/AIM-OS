# r46 Late-Stage Verifier Synchronization

The final ISO verifier now derives its expected late-stage breadcrumb from the canonical `installer/late.sh` template. This fixes the false failure caused by the verifier requiring the retired r38 breadcrumb while the generated ISO correctly carried the r45 late-stage implementation.

The embedded self-test requires the synchronized template-to-ISO comparison and rejects reintroduction of the hard-coded r38 verifier condition.
