# SDD Skill: grill-me

Walk every unresolved branch of the request decision tree one round at a time (`Q1`, `Q2`...):
1. Inspect existing code (`app/discounts.py`, `tests/test_discounts.py`) and approved L9 project memory first — never ask what can already be verified in the repository.
2. For each unresolved question, assign `owner_role` (`product_owner` or `tech_lead`) and provide a clear recommended default.
3. Freeze `SPEC.md` only when all branches are resolved (`flagged_concerns = 0`).
