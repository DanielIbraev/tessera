# Sample recordings

`adsb_lol_2026-12-10_sample.jsonl.gz`: 10 minutes of aircraft within 30 nautical miles of
campus on December 10, 2026 (2,080 position reports, 42 aircraft), pulled from the
[adsb.lol](https://www.adsb.lol/) API. Military-flagged aircraft and every report within
10 km of Westover Air Reserve Base were removed with `python -m server.ingest.sample`.

License: this file is derived from adsb.lol data and is shared under the
[Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/), not the
repo's MIT license. © adsb.lol contributors.

Replay it on the map:

```bash
python -m server.run --source replay --speed 4 --file data/samples/adsb_lol_2026-12-10_sample.jsonl.gz
```
