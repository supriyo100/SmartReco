"""The harness around every model call (see README §Harness).

    prompts     versioned prompt files                     get_prompt()
    llm         one traced entry point with repair retry   complete()
    budget      per-user daily tokens in Redis             check_and_charge()
    guardrails  input screen, budget, output grounding     *Middleware
    tools       typed, role-checked tools                  typed_tool()
"""
