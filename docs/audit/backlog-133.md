# Original 133-item Clickthrough backlog

This is the original capability inventory for item-by-item review. It is not a completion claim.

Scope remains: a useful free local core, with Claude Code primary. Commercial items 99–123 are intentionally deferred to a separate private implementation. Codex/Cursor product expansion and the Codex benchmark remain deferred. Consolidated or rejected infrastructure ideas do not require separate implementations. Do not expand scope merely to close an original wish-list item.

Use VERIFIED only for a precisely scoped capability with applicable execution evidence. Distinguish IMPLEMENTED, PARTIAL, SKILL ONLY, MISSING, BROKEN, CONSOLIDATED, DEFERRED and REJECTED. A consolidated row must identify its destination and that destination's actual state. Keep original-ID accounting separate from the number of unique implementations or tickets.

The earlier 39-active-item tally was a scoped delta assessment. A subsequent independent full-suite review reports additional defects and integration failures. Reassess the affected previously verified items before issuing a new count; do not treat 39 as the current authoritative remainder or as release readiness. The historical CSV is supplied for reconciliation, not as current verified truth.


## Product capabilities (1–78)

1. **Persistent product memory:** Retain product knowledge across agent sessions.

2. **Requirements importer:** Extract requirements from documentation, specifications, tickets and code.

3. **Approved behaviour library:** Store human-approved product expectations.

4. **Automatic user-flow discovery:** Discover pages, endpoints, commands, actions, jobs and workflows.

5. **Requirement conflict detection:** Identify contradictory expectations.

6. **Missing requirement detection:** Flag assumptions and unclear intended behaviour.

7. **Product knowledge change detection:** Detect when stored requirements become outdated.

8. **Fresh-context plan reviewer:** Independently review the proposed testing plan for missing cases and incorrect assumptions.

9. **Claude Code integration:** Native skills, plugin installation and supported lifecycle hooks.

10. **Codex integration:** Compatible skills and native evidence collection. Deferred for now.

11. **Cursor integration:** Compatible workflows. Deferred for now.

12. **MCP server:** Expose useful Clickthrough capabilities to coding agents.

13. **Unified CLI:** Initialize, audit, execute, verify, resume and report through coherent commands.

14. **Native-tool evidence adapters:** Accept evidence from existing browser, computer-use, terminal and API tools.

15. **Automatic post-build verification:** Trigger applicable verification after coding work is completed.

16. **Cross-agent and cross-session handoffs:** Continue audits without rediscovering completed work.

17. **Automatic environment discovery:** Detect frameworks, dependencies, databases and services.

18. **Reusable sandbox environments:** Disposable test copies of applications.

19. **Test data seeding:** Generate useful and repeatable test data.

20. **Test account management:** Support administrators, viewers, guests and other applicable roles.

21. **Environment reset and cleanup:** Restore known state and remove temporary resources.

22. **Production protection:** Prevent unauthorized access to production systems, credentials and data.

23. **Service simulation:** Provide reusable doubles for email, payment, AI and webhook services.

24. **Environment snapshots:** Preserve reproducible failing conditions where supported.

25. **Bad-day testing:** Reusable failure and recovery scenarios.

26. **Network fault injection:** Disconnects, latency, dropped responses, timeouts and failed requests.

27. **Duplicate-action testing:** Double submissions, retries and duplicate side effects.

28. **Multi-user testing:** Coordinate multiple users interacting with shared application state.

29. **Race-condition testing:** Concurrent updates, lost updates and conflicting operations.

30. **Permission testing:** Unauthorized access, tenant isolation and revoked permissions.

31. **Time-based testing:** Expired invitations, sessions, subscriptions, trials and scheduled behaviour.

32. **Configuration coverage:** Select useful combinations of roles, plans, flags, devices and settings.

33. **Visual testing:** Identify overlapping controls, broken layouts and hidden elements.

34. **Responsive testing:** Verify journeys on applicable desktop, tablet and mobile configurations.

35. **Accessibility testing:** Integrate existing scanners and keyboard interaction checks.

36. **AI application testing:** Verify tool calls, memory, handoffs, instruction changes and agent side effects.

37. **Customer complaint reproduction:** Turn support reports into reproducible bugs and regression scenarios.

38. **Structured evidence records:** Connect requirements, assertions, executions and observations.

39. **Actual outcome verification:** Verify persisted data, files, messages, emails and other side effects.

40. **Automatic evidence capture:** Collect available screenshots, traces, logs, recordings and request transcripts.

41. **Evidence integrity checking:** Detect stale, missing, altered or incorrectly associated artifacts.

42. **Protected assertions:** Detect unauthorized weakening, deletion or alteration of approved checks.

43. **False-pass prevention:** Reject unsupported success claims.

44. **Flaky-test detection:** Identify inconsistent results and retain failed attempts.

45. **Independent evidence review:** Fresh-context reviewers challenge findings and claimed successes.

46. **Scoped readiness verdicts:** Clearly distinguish verified, failed, blocked, untested and not-applicable behaviour.

47. **Mutation testing:** Introduce controlled faults in disposable environments to verify test effectiveness.

48. **Verifier self-testing:** Test Clickthrough against fabricated results, missing evidence and weakened checks.

49. **Persistent bug memory:** Retain confirmed bugs after they are fixed.

50. **Regression test library:** Preserve reviewed, executable regression checks.

51. **Automatic fix verification:** Reproduce failures before fixes and verify the corrected behaviour afterward.

52. **Before-and-after comparisons:** Show exactly how observed behaviour changed.

53. **Change-aware testing:** Select user journeys affected by code changes.

54. **Requirement-to-code mapping:** Connect product behaviour to affected implementation.

55. **Coverage gap detection:** Identify applicable behaviours that have not been verified.

56. **Safe test maintenance:** Update outdated tests without silently changing approved expectations.

57. **GitHub CI integration:** Run applicable verification on pull requests.

58. **Protected release gates:** Prevent unsupported or failed readiness claims from satisfying required checks.

59. **One-command installation:** Easy, repeatable installation and upgrades.

60. **Interactive onboarding:** Understand the repository and explain the recommended checks.

61. **Local dashboard:** View requirements, flows, bugs and verification results.

62. **Visual product-flow map:** Understand relationships between user journeys.

63. **Evidence viewer:** Inspect screenshots, assertions, logs and traces together.

64. **Bug reproduction commands:** Reproduce specific failures without repeating the entire audit.

65. **Historical reports:** Compare verification results across revisions.

66. **Persistent progress and resume:** Recover interrupted audits and continue unfinished work.

67. **Execution budgets:** Control runtime, retries and model usage where supported.

68. **Parallel testing:** Safely execute independent tests concurrently.

69. **Evidence privacy:** Protect credentials, private data and sensitive artifacts.

70. **Shareable reports:** Export useful, sanitized verification results.

71. **Demo applications with planted defects.**

72. **Standalone Claude versus Claude with Clickthrough benchmark.**

73. **Standalone Codex versus Codex with Clickthrough benchmark.** Deferred until Codex support resumes.

74. **Bug detection and false-positive measurements.**

75. **Token consumption, cost and execution-time comparisons.**

76. **Public reproducible benchmark results.**

77. **Real-world project case studies.**

78. **Documentation and interactive quickstart.**


## Execution engine (79–98)

79. **Local execution engine:** Execute verification commands on the developer's machine.

80. **Background daemon:** Optionally trigger verification while developers work.

81. **Git change watcher:** Detect relevant code changes.

82. **Incremental execution:** Avoid unnecessary executions by selecting affected checks.

83. **Dependency graph:** Understand relationships between implementation and product behaviour.

84. **Execution caching:** Reuse valid computations where safe.

85. **Warm environments:** Reuse initialized test services where isolation permits.

86. **Parallel task scheduler:** Coordinate independent verification tasks.

87. **Distributed workers:** Execute across multiple machines.

88. **Pipeline configuration:** Define verification, build, lint and test commands.

89. **GitHub Actions importer:** Reuse compatible existing workflow definitions.

90. **GitHub App or direct Checks API integration:** Publish verification results without requiring Actions execution.

91. **Resource management:** Control concurrency, CPU, memory and execution limits.

92. **Secure worker isolation:** Prevent untrusted code from accessing host secrets and other workloads.

93. **Stale-run cancellation:** Stop obsolete verification after newer changes arrive.

94. **Shared execution cache:** Reuse valid results between workers or developers.

95. **Execution history:** Retain previous runs and failures.

96. **Cost and time analytics:** Measure actual execution savings.

97. **Agent feedback loop:** Return actionable failures directly to the coding agent.

98. **Hybrid execution:** Support local execution, private servers and existing CI tools where appropriate.


## Deferred commercial platform (99–123)

99. **Open-source core and commercial cloud separation.**

100. **Hosted cloud dashboard.**

101. **User authentication.**

102. **Organizations and workspaces.**

103. **GitHub App onboarding.**

104. **Repository synchronization.**

105. **Bring-your-own-key or supported bring-your-own-agent access.**

106. **Hosted model usage.**

107. **Managed sandbox provisioning.**

108. **Remote worker registration.**

109. **Secure job queue.**

110. **Usage metering.**

111. **Stripe subscriptions.**

112. **Compute credit system.**

113. **Spending limits.**

114. **Plan entitlement management.**

115. **Cloud artifact storage.**

116. **Shared product memory.**

117. **Scheduled verification.**

118. **Post-deployment verification.**

119. **Slack and Linear integrations.**

120. **Team permissions and audit logs.**

121. **Self-hosted deployment option.**

122. **CI cost comparison analytics.**

123. **Public pricing and documentation website.**


## Software-factory ideas (124–133)

124. **Anti-slop checks:** Integrate linting and appropriate static-analysis tools.

125. **Architecture guardrails:** Prevent violations of important architectural boundaries.

126. **Code-quality regression tracking:** Identify growing complexity and duplication.

127. **Review-to-rule conversion:** Turn recurring review feedback into durable checks.

128. **Automatic feedback loop:** Send actionable verification failures back to implementation agents.

129. **Engineering decision memory:** Record architectural decisions and reasoning.

130. **Risk-based planning:** Apply stronger scrutiny to consequential changes.

131. **Feature-flag verification:** Separate experimental and production configurations.

132. **Progressive delivery verification:** Verify behaviour during staged deployments.

133. **Human approval gates:** Escalate consequential decisions and unresolved uncertainty.

