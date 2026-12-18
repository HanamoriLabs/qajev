"""Build the suite selection and concurrency arguments used by the MCP tool."""


def suite_args(path, jobs, only, cost_cap):
    args = ["run", path]
    # One worker is already the CLI default. The Cloud browser rejects any --jobs flag.
    if jobs != 1:
        args += ["--jobs", str(jobs)]
    for name in only or ():
        args += ["--only", name]
    if cost_cap is not None:
        args += ["--cost-cap", str(cost_cap)]
    return args
