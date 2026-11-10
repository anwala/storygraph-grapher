# [storygraph-grapher](http://storygraph.cs.odu.edu/)
Git repo for storygraph graph generator

## Config
The grapher reads its config from the ```config``` folder, which is built into the image:

| File | Contents |
|---|---|
| ```config/settings.json``` | Settings, such as the interval between runs and the similarity thresholds |
| ```config/feeds.json``` | The graph's name, which names its output folders, plus the RSS feeds and each feed's political leaning |

Changing the config means rebuilding the image.

```clust-skip-ent-classes``` in ```settings.json``` is an empty placeholder, so get the production value from the maintainer for real deployments.

## Data folder
The grapher writes its output to the data folder, which is ```/data``` in the container. It creates ```graphs/``` and ```logs/``` on startup, so nothing needs to be set up beforehand, but the folder must be writable. docker-compose.yml mounts ```./data``` next to the compose file. To put the output somewhere else, change the host side of the ```grapher``` volume:

```yaml
volumes:
  - /host/path/to/data:/data
```

## To build/run images/containers
docker-compose runs a single pass and exits, the same as the Kubernetes CronJob in ```k8s/```:

```
.../storygraph-grapher$ docker-compose build
.../storygraph-grapher$ docker-compose run --rm grapher
```

To keep it running and repeat at the interval set in the config (10 minutes in the sample) instead:

```
.../storygraph-grapher$ docker-compose run --rm grapher ./genStoryGraph.py --stay-alive
```

Each pass asks the Internet Archive to save every RSS feed it reads. If a save fails, the grapher reads the live feed instead.

## To check how a run went
A clean exit does not mean a run worked, because the grapher logs most errors and carries on. These are written while it runs:

| Where | What |
|---|---|
| Container logs: ```FEED_FAILED``` | A feed that returned no links |
| Container logs: ```FEED_SUMMARY``` | Feed totals for the pass |
| Container logs: ```ARTICLE_NO_ENTITIES``` | A story with no entities, so it can't link to other stories. This happens when it has no text, or under 100 tokens of it. |
| Container logs: ```EMPTY_FIELD``` | A field that came out empty, and why. ```field``` is ```published```, ```text```, ```entities``` or ```title```, and ```reason``` says what happened, such as ```missing_in_entry```, ```page_download_empty```, ```page_blocked``` (a bot check instead of the article; ```blocker``` names it when it can tell) or ```under_100_tokens```. |
| ```logs/<graph name>/empty-fields/empty-fields-<date>.txt``` | Every ```EMPTY_FIELD``` line, with a timestamp. Dates are UTC. |
| ```logs/<graph name>/summaries/summary-<date>.txt``` | One line per finished pass, with feed and story counts and any failed feeds. Dates are UTC. |
| ```logs/<graph name>/errors.txt``` | Errors caught during runs |

Paths are relative to the data folder. A missing line in the daily summary means that pass did not finish. Also check that new files are appearing in ```graphs/```, because a failed graph write can still produce a summary line.

## To shutdown container
```
.../storygraph-grapher$ docker-compose down
```
