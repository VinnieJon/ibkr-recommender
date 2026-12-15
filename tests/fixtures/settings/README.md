# Settings files from before a change

| File | What it is | What the tests hold |
|---|---|---|
| `example-before-adr-0019.yaml` | `config/settings.yaml.example` exactly as it stood at commit `019e4e9`, the last before congressional trades were retired (Iter 6 t18, ADR 0019): the `congress` section, `sources.house`, `sources.senate`, `sheets.congress_tab_id`, `paths.archive_dir` | A copy shaped like it — the host's own file was made from it — still loads once its contact address is filled in, the retired keys dropped unread and named (`tests/test_config.py`) |

The contact address is the example's placeholder, which the loader refuses: the test replaces it, as
a real copy must. No file here holds a secret, an account id or a spreadsheet id.
