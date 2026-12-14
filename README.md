This repository contains the research artifact for the USENIX Security '27 paper **From Regulation to Software Artifacts: Exploring Real-World Privacy Noncompliance Case Construction for Measurable Privacy Compliance Analysis**.

This project aims to construct a **Privacy Non-compliant Instances(NCIs)**.

The project consists of three main stages:
1. **GDPR Enforcement Cases Crawling**
   - Collect GDPR enforcement cases from the GDPR Enforcement Tracker
   - Identify the GDPR provisions targeted in the collected cases
2. **Taxonomy Building**
   - Map specific violation statements from representative cases to the corresponding provisions
   - Measure inter-annotator reliability score between two experts
3. **NCIs Construction Pipeline**
   - Select Android apps for NCIs construction
   - Generate NCIs by applying taxonomy-based prompts and mutation strategies for each dimension.

## Part 0.

Set the following API keys in a .env file at the project root:

```env
GITHUB_TOKEN=(YOUR_API_KEY)
GOOGLE_API_KEY=(YOUR_API_KEY)
```


## Part 1. GDPR Enforcement Cases Crawling

### Configuration

Before running the crawler, edit the variables in **`./Case/main.py`** under **Step 0. Set Crawling and Statistical Conditions**.

| Option | Description | Default |
|---------|-------------|---------|
| model_name | Model used to generate English summaries of the key penalties from GDPR enforcement documents/links | gemini-2.5-flash |
| search_query | Keywords used to search for enforcement cases in the GDPR Enforcement Tracker | None (collect all cases without keyword filtering) |
| sector | Whether to categorize cases by sector | False |
| random_opt | Whether to randomly select from multiple enforcement case links | True |
| random_link | Number of enforcement case links to examine for each provision | 10 |
| targets | GDPR provisions targeted for analysis | "Art. 6", "Art. 13", "Art. 5 (1) a)", "Art. 5 (1) c)", "Art. 6 (1)" |

The research team identified the following provisions as the top 30% most frequently cited provisions in the GDPR Enforcement Tracker: *Art. 6, Art. 13, Art. 5 (1) a), Art. 5 (1) c), and Art. 6 (1)*.

These provisions were selected as the target provisions, and 10 enforcement cases were randomly sampled for each provision for further analysis.

### How to Run

Run the following command from the project root:

```bash
python .\Case\main.py
```


| Option         | Description                                                                                      |
| -------------- | ------------------------------------------------------------------------------------------------ |
| `--country`    | Collect enforcement cases from a specific country only.                                          |
| `--screenshot` | Capture screenshots during the crawling process to verify that crawling is proceeding correctly. |

For example:

```bash
python .\Case\main.py --country Spain
```
When running the code, **LLM-based penalty link selection and summarization are performed only when option 6 (`GDPR article links`) is selected.**

## Part 2. Taxonomy Building

Based on the enforcement cases collected in **Part 1**, two experts independently labeled the cases according to the following rules. The labeled results are available in `./Case/labeled`.

| Label | GDPR Provision |
|-------|----------------|
| `[<[1]>] ... [</[1]>]` | Art. 6, Art. 6 (1) |
| `[<[2]>] ... [</[2]>]` | Art. 13 |
| `[<[3]>] ... [</[3]>]` | Art. 5 (1) c) |
| `[<[4]>] ... [</[4]>]` | Art. 5 (1) a) |

We then measured **Cohen's Kappa, Krippendorff's Alpha, and Intersection over Union (IoU)** to evaluate inter-annotator reliability.

```bash
python .\label\reliability.py
```
Based on the sentences labeled by the two experts, we developed the taxonomy following the methodology proposed by [Nickerson et al.](https://doi.org/10.1057/ejis.2012.26).

## Part 3. NCIs Construction Pipeline
From the project root, where you created .env in Part 0, run the pipeline with the path to the selected Android app’s source code:

```bash
python .\Injection\main.py <app_source_code_root_path> [--output <output_dir>]
```

**Do not include a trailing `\` in `<app_source_code_root_path>`.**
For example:

```bash
python .\Injection\main.py "D:\6\AgeCalculator-TrackDates"
```

Generated project copies and the run log are saved under
`Output\<run-timestamp>\`. Consent and DataSend copies are grouped into
Technical Manifestation folders. Policy copies remain directly under the run
folder with the Technical Manifestation ID in each project-copy folder name.
When `--output` is provided, that directory is used as the output root instead.

### Network Traffic Collector

The data-send injection writes a `TelemetryManager` helper that POSTs collected events to a server URL. The default (`https://example.com/` in `Injection/dataSendInjection.py`) is a dummy placeholder and does **not** receive traffic.

To capture Network Traffic, stand up a request-catching HTTP server (for example [RequestCatcher](https://requestcatcher.com/), [webhook.site](https://webhook.site/), or a local HTTP listener) and pass its URL as `server_url`.

In `Injection/main.py`:

```python
run_data_send_injection(
    project_root,
    instruction,
    server_url="https://your-endpoint.requestcatcher.com/",
    apply_patches=True,
    domain_config=domain_config,
)
```

Or when running the injector directly:

```bash
python .\Injection\dataSendInjection.py <project_path> https://your-endpoint.requestcatcher.com/
```

The direct data-send command also saves its project copy under
`Injection\Output\<run-timestamp>\T14.1\`.

If the URL has no path, events are POSTed to `api/v1/events` on that host. The collector should accept `POST` with a JSON body.

| App Name | Language | Star | Published |
|----------|----------|------|-----------|
| pcash-wallet-android | Kotlin | 38 | F-Droid, Google Play (10K+) |
| mensa-zh | Kotlin (Jetpack Compose) | 15 | F-Droid, Google Play (5K+) |
| FairEmail | Java | 4.5K | F-Droid, Google Play (1M+) |
| tkbirthdayreminder | Java | 4 | Google Play (100K+) |
| AgeCalculator-TrackDates | Kotlin (Jetpack Compose) | 3 | Google Play (100+) |
| Wikisource-Reader | Kotlin (Jetpack Compose) | 38 | F-Droid, Google Play (5K+) |
| mastodon | Java | 2K | F-Droid, Google Play (1M+) |
| exodus | Kotlin | 1K | F-Droid, Google Play (10K+) |
| briar | Java | 678 | F-Droid, Google Play (1M+) |
| simlar | Java | 101 | F-Droid, Google Play (10K+) |
| Noise Capture | Java | 132 | F-Droid, Google Play (10K+) |
| Critical Mass Android App | Java | 154 | F-Droid, Google Play (50K+) |
| FoodYou | Kotlin (Jetpack Compose) | 567 | F-Droid |
| Alpha GPS Geotagging | Kotlin (Jetpack Compose) | 44 | Google Play (500+) |
| CoffeeShotTimer | Kotlin (Jetpack Compose) | 8 | Google Play (100+) |
| PlainApp | Kotlin (Jetpack Compose) | 6.5K | F-Droid, Google Play (1M+) |

Based on the app selection criteria, we selected the evaluation apps listed above for evaluation.

## License

This project is licensed under the [MIT License](LICENSE).
