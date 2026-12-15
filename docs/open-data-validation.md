# Public data acceptance

Sources: official USGS FDSN catalog and Ridgecrest ShakeMap product (event ci38457511).
The test imports real observations from 2019-07-04 through 2019-07-11 UTC in a bounded
Southern California geographic window; a wider July 2019 catalog supplies semantic
distractors. Original JSON and image bytes and their SHA-256 digests are retained
in the temporary fixture. USGS may revise historical data; expectations are computed
from the exact fetched raw snapshot, not hardcoded counts.

Run: pip install -r requirements-open-data.txt
Then: python -m pytest -q -s tests/open_data_acceptance.py

The actual FastEmbed BAAI/bge-small-en-v1.5 model is downloaded and run locally
(no API key, no mocked embedding vectors). Test assertions compare direct results
against raw records, daily counts against independent Python computation, expected
event against semantic top-5, retrieved image bytes against the original digest,
live external API search, three-source hybrid and automatic routing/authorization.
This is a finite acceptance suite, not a proof of perfect accuracy. Image search
is metadata/caption-based, not native pixel similarity; LLM planning and vision
answer generation are not exercised because no actual LLM endpoint is supplied.
Database data are loaded into SQLite; existing CI separately exercises live PostgreSQL
and MySQL against synthetic fixtures. Qdrant, object storage, distributed indexing
and the enterprise gates remain outside this suite.

References:
https://earthquake.usgs.gov/fdsnws/event/1/
https://earthquake.usgs.gov/earthquakes/eventpage/ci38457511/shakemap
https://qdrant.github.io/fastembed/Getting%20Started/
