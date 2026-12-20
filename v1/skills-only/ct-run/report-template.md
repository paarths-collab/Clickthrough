# Clickthrough check, <UTC date and time>

- Version tested: commit <sha> (or: not a git repository); uncommitted files: <count>: <up to 20 names>; fingerprint: <value>
- Data: <each service and where it points>
- App: started with `<command>` at <address>; confirmed by <how, such as lsof showing the process you started>
- Journey list: confirmed by the user in this conversation on <date> | confirmed by the user on <date>, run <folder> (list unchanged) | not reviewed by a person
- Independent: yes, this session did not build or change the product | no, this session built or changed it
- Installed for this check: <what, or nothing>

| Flow | Priority | Result | What happened | Evidence |
|------|----------|--------|---------------|----------|
| F1 Sign up | P0 | checked | account created; found again after signing in from a new browser context | evidence/F1/ |

Of <N> listed journeys: <a> checked, <b> failed, <c> couldn't verify. Journeys not on the list were not checked.

Not verified:
- <flow, or part of the product>: <why>

Limits: these results come from an agent following the Clickthrough skills. Nothing enforces the steps or proves the running app was built from the recorded source; the evidence files are what support each result.
