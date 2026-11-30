The launcher is the only runtime entry point. Prepare the original scan root as
one argument, quoted for the current shell, using `manage project <input-path>`.
For an omitted input path use `.`. This records the root and the stable managed
Python dispatcher in the effective output directory; it leaves existing graph
data and `.graphifyrc` in place.

```bash
graphify-plugin manage project .
```

Every Python snippet below runs through `graphify-plugin python`; it never reads
an old interpreter pin. If `GRAPHIFY_OUT` selects a custom output directory,
interpret the workflow's `graphify-out/` artifact references as that effective
directory. Use `graphify-plugin manage project --show` to obtain the exact paths.
Keep code, file paths and credentials as arguments/data, never interpolate them
into executable Python source.
