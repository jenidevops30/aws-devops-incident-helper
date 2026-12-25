# Phase 3.9.16 — Secure AWS Evidence Producer Deployment and E2E Integration

## Milestones

- [x] 3.9.16.1 Inspect Phase 3.9.15 contract and identify integration gaps
- [x] 3.9.16.2 Correct producer request contract with required incident context
- [x] 3.9.16.3 Move correlation verifier secret retrieval to Secrets Manager
- [x] 3.9.16.4 Add SAM infrastructure template for non-production deployment
- [x] 3.9.16.5 Scope producer and verifier IAM permissions
- [ ] 3.9.16.6 Add local end-to-end integration tests
- [x] 3.9.16.7 Add deployment, verification, and rollback documentation
- [ ] 3.9.16.8 Validate IaC and CI
- [ ] 3.9.16.9 Deploy to non-production and verify live AWS evidence
- [ ] 3.9.16.10 Record operational evidence and cleanup decision

## Completion status

Repository implementation is in progress. Live AWS deployment is deliberately
gated on confirmation of the selected Region, non-production log group,
correlation Lambda execution role, secret ARN, and spend-limit status. No AWS
resources have been created by this phase.
