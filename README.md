# [storygraph-grapher](http://storygraph.cs.odu.edu/)
Builds the StoryGraph news graphs. Each pass reads a set of RSS feeds, takes the newest stories from each, extracts their entities (people, places, organizations, dates and so on), and links stories that share enough entities. The graph for each pass is added to that day's file in the data folder.

## Before you run it
Check these values first. Everything not listed here can stay as it is.

### `docker-compose.yml`
| Line | Default | Change it when |
|---|---|---|
| `image:` | `acnwala/storygraph-grapher:latest` | You push the image to a different Docker Hub account or registry |
| `volumes:` | `./data:/data` | You want the output somewhere other than `./data`. Change the left side only: `/your/path:/data` |
| `command:` | `./genStoryGraph.py` (one pass, then exit) | You want it to keep running. Use `./genStoryGraph.py --stay-alive` to repeat a pass every 10 minutes |

### `k8s/storygraph.yaml`
| Line | Default | Change it when |
|---|---|---|
| `claimName:` | `<CLAIM_NAME>` | **Always.** Set it to an existing PersistentVolumeClaim for the data folder. About 10Gi is enough: graphs grow about 16MB a day. Don't share a claim with another app |
| `image:` | `acnwala/storygraph-grapher:latest` | Same as in `docker-compose.yml` |
| `schedule:` | `"*/10 * * * *"` (every 10 minutes) | You want passes more or less often |

### `config/settings.json`
| Setting | Default | Change it when |
|---|---|---|
| `clust-skip-ent-classes` | `[]` | **For production.** It's a placeholder, so get the real value from the maintainer |
| `log-days-to-keep` | `7` | You want more or fewer days of logs kept |

`config/feeds.json` holds the graph's name (it names the output folders), the RSS feeds, and each feed's political leaning. The config is built into the image, so after changing either config file, [update the image](#update-the-image).

## Run it
**Docker Compose**, one pass:
```
docker compose pull              # or "docker compose build" to build from this folder
docker compose run --rm grapher
```

**Kubernetes**, a CronJob that runs one pass on the schedule and never two at once:
```
kubectl apply -f k8s/storygraph.yaml
kubectl create job --from=cronjob/storygraph-grapher first-run   # run a pass now instead of waiting
kubectl logs -f job/first-run
```

## Update the image
After changing the code or the config, rebuild and push. Pushing needs a login with access to the account in `image:`.
```
docker login
docker compose build
docker compose push
```
The CronJob pulls the image on every pass, so it uses the new image from the next pass on, with no redeploy.

## Output
The data folder is `/data` in the container: the `volumes:` path with Docker Compose, the claim on Kubernetes. The grapher creates everything in it.
```
graphs/<graph name>/<YYYY>/<MM>/<DD>/graphs-<date>.jsonl.gz   one line per pass, never deleted
logs/<graph name>/<date>/summary.txt                         one line per finished pass
logs/<graph name>/<date>/errors.txt                          errors caught during passes
logs/<graph name>/<date>/empty-fields.txt                    fields that came out empty, and why
```
Dates are UTC. Only the newest `log-days-to-keep` days of logs are kept.

## Check how a run went
The grapher logs errors and carries on, so a clean exit doesn't mean a pass worked. Check:

- **`summary.txt`**, for example `feeds_ok=15 feeds_failed=1 stories=70 stories_no_entities=23 links=38 failed_feeds=...`. A missing line means the pass didn't finish.
- **`errors.txt`**. It's created empty at the end of each pass, so an empty file means nothing was caught.
- **The container logs**, for these lines:
  - `FEED_FAILED`: a feed returned no stories.
  - `ARTICLE_NO_ENTITIES`: a story with no entities, so it can't link to others.
  - `EMPTY_FIELD`: a field that came out empty, with a `reason`, such as `page_blocked` (the site returned a bot check instead of the article), `missing_in_entry` or `under_100_tokens`.

Each pass also asks the Internet Archive to save every feed it reads. When the save fails, which is often a rate limit, the grapher reads the live feed instead.
