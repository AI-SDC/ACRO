# Design Brief: Ontology-Driven ACRO

> **Status**: Describes the current ACRO design and federated evidence export. Trusted aggregator processing is a proposed integration, not an ACRO feature.

## Table of Contents

1. [Rationale](#rationale)
2. [Chosen Solution](#chosen-solution)
3. [Flowchart](#flowchart)
4. [Implications](#implications)
5. [Process Flow Details](#some-more-detail-on-process-flow)
6. [Features Built](#features-built)
   - [Core Architecture Components](#core-architecture-components)
   - [Data Processing Features](#data-processing-features)
   - [Integration & Usability Features](#integration--usability-features)
   - [Testing & Validation Infrastructure](#testing--validation-infrastructure)
   - [Developer Experience Features](#developer-experience-features)
   - [Backward Compatibility & Migration](#backward-compatibility--migration)
7. [Test Architecture and Coverage](#test-architecture-and-coverage)
8. [Internal Function Reference](#internal-function-reference)
9. [Execution Workflows](#execution-workflows)
10. [Shared Functionality](#shared-functionality)
11. [Federated Evidence and Trusted Aggregator](#federated-evidence-and-trusted-aggregator)
12. [Extending ACRO](#extending-acro)
13. [Appendix A: Glossary](#appendix-a-glossary)
14. [Appendix B: Evidence Bundle Reference](#appendix-b-evidence-bundle-reference)
15. [References](#references)

---

## Rationale

The previous ACRO versions had significant architectural limitations that made them difficult to maintain and extend:

**Problem 1: Hard-coded Check Selection**
- No simple way to document which checks were run and why
- Difficult to verify compliance with statbarns knowledge base
- Adding new analysis types required code changes throughout the codebase
- Core functions like `acrotables` became bloated and hard to understand
- Limited ability to provide context-specific help to researchers

**Problem 2: Table Dimension Loss**
- Previous versions removed empty rows/columns from output
- Created challenges when applying suppression
- Opened vectors for class disclosure and inference attacks

**Problem 3: Suppression Mask Approach**
- Applying masks to suppress tables made it very difficult to correctly recompute marginal totals
- Particularly problematic for means, medians, and other aggregation functions

**Problem 4: Centralized Architecture**
- Couldn't separate evidence collection from check logic
- Could not export evidence for later federated assessment
- Both processes had to happen simultaneously in standalone mode

## Chosen Solution

The solution centers on an **ontology-driven architecture** that separates concerns and supports later federated evidence handoff:

### 1. Formal Ontology Integration

ACRO uses lookup data derived from the **statbarnsdc ontology** (w3id.org/statbarnsdc). The packaged JSON files are loaded during session initialization. This enables:
- Analysis types are specified by ontology reference, not hard-coded
- Automatically determines applicable statbarns (statistical disclosure categories), risks, checks, and mitigations
- All evidence collection and checking logic is ontology-aligned

Since TRE airlock procedures prevent on-the-fly web access, we provide `ontology_handler.py` that pre-generates four JSON lookup tables:
- **`analyses.json`**: Maps 20+ analysis types (OLS, GLM, Histogram, Crosstab, etc.) to their properties
- **`checks.json`**: Defines 8 ontology check types with evidence requirements (mapped alongside `MissingCheck` and `AllSameValuesCheck` in `sdcchecks.py`)
- **`statbarns.json`**: Risk categories and mitigation strategies per analysis type
- **`risks.json`**: Risk level definitions and severity mappings

These JSON files are included in releases and accessible within the TRE. This design keeps the knowledge representation separate from Python logic. The packaged JSON lookup data is generated from the ontology and included in ACRO releases.

### 2. Dimension Preservation

We now enforce `dropna=False` on the `crosstab` and `pivot_table` calls ACRO makes (including the evidence-gathering calls in `table_utils.py`), preventing loss of dimension values when cells are empty. This combined with `CategoricalDtype` means sparse combinations survive redaction.

### 3. Record-Level Redaction

Instead of applying suppression masks, we:
1. Identify records in disclosive cells
2. Remove those records
3. Re-run the table creation process

ACRO reruns the table calculation on the remaining records. Pandas then recalculates the margins from those records.

### 4. Separated Evidence & Checking

Evidence collection and logical testing are now separate operations:
- **Evidence collection**: Gathers data needed for checks (counts, DoF, etc.)
- **Logical testing**: Applies decision rules to evidence

This separation supports federated evidence export. ACRO can write evidence for later processing, while standalone mode collects evidence and runs checks in sequence. ACRO itself does not implement the aggregator.

## Flowchart

Visual representation of the three-phase workflow:

```mermaid

flowchart LR

  subgraph INIT["Session Initialisation"]
        direction TB
        A([acro session
           created]) --> B[Create SDCChecks
                                 instance];
        B --> C[populate instance];
        B1[(Local copy
           of SDCStatbarn
           ontology)] --> C;
        B2[(risk
            appetite)]--> C;
        C --> SDCParams@{ shape: bow-rect, label: "SDC session params." };
    end
  subgraph Evidence["Collect Evidence"]
      direction TB
      SDCParams2@{ shape: bow-rect, label: "SDC session params." }
      D[analysis method called];
      D --> E{Table or Regression};
      E -- table/plot --> G[collect list of summary
                            statistics requested];
      G --> H["make  TableDetail
       instance"];
      E -- regression --> F[collect type
                             of regression];
      F --> I[lookup lists of
                statbarn, risks
                 and checks];
      H --> I;
      SDCParams2-->I;
      I --> J[lookup list of evidence
       required for checks];
      SDCParams2 --> J;
      SDCParams2 -->H;
      J -->K[collect evidence in _SDCEvidence_ instance];
      K -->  TheEvidence@{ shape: bow-rect, label: "SDCEvidence instance." };

  end
  subgraph Output["Output"]
      direction TB
      TheEvidence2@{ shape: bow-rect, label: "SDCEvidence instance." } -->K1{Federated mode?};
      K1 -- YES --> K2[export evidence bundle];
      K1 -- NO -->  L{run checks on evidence};
      L -- pass --> M[add record to acro session];
      L -- fail and suppress --> N[identify and redact vulnerable records, rerun analysis];
      N --> M;
      L -- fail and round --> O[round outputs to appropriate base];
      O --> M;
      L -- review --> M;
      M -->ACROitem@{ shape: bow-rect, label: "ACRO record" };
    end

INIT --> Evidence;
Evidence --> Output;



```

## Implications

The architecture required creating several new classes and components to support the new design:

### Class Diagram

![ACRO architecture diagram](./classes_acro.png)

### Key Components

**1. TableModelDetails** - Standardized Interface for Tables

A concrete class that provides a unified interface for all table-based analyses (crosstab, pivot_table, histogram, pie, survival, etc.).

- **Why needed**: Different table commands have different APIs but share similar SDC requirements. By standardizing the interface, we avoid repeated code and type checking.
- **Core capabilities**:
  - Stores row/column/value specifications and aggregation functions
  - Preserves categorical dimension ranges via `CategoricalDtype` (prevents dimension loss during redaction)
  - Generates evidence tables: `get_count_table()`, `get_table_newagg(newaggfunc)`, `get_allfalse_table()`, `get_zeros_table()`
  - `get_crosstab_args()`: returns `(index, columns)` tuple for passing to `pd.crosstab`
  - `get_crosstab_kwargs()`: returns a cleaned kwargs dict suitable for a crosstab call (strips pivot-only keys such as `observed`, `sort`, `index`, `columns`, `fill_value`, `bins`)
  - `get_pivot_data()`: extracts index/columns/values series into a working DataFrame for pivot_table redaction and single-axis evidence generation; adds a `dummy` column when only one column is present
  - `get_dimension_names()`: returns the combined list of index and column series names, used to identify dimensional variables during redaction
  - `get_variable_type_dict()`: extracts the `{"dependent": ..., "independent": [...]}` FAIR metadata dictionary from `variable_metadata`
  - `_get_axis_metadata(axis, where)`: builds the variable metadata dict for one axis (`index` or `columns`), recording dtype, `CategoricalDtype` categories via `utils.get_catdtype()`, and whether the variable is a dimension or measure
  - `_get_variable_metadata(index, columns, values)`: combines `_get_axis_metadata()` for `index` and `columns` with the `values` measure entry into `variable_metadata`
- **Impact**: Running checks that require different aggregation functions (e.g., count vs. sum) can reuse the same TableModelDetails instance

**2. SDCChecks Class** - Risk Assessment Orchestration

Manages the evidence collection and check execution pipeline, with associated dataclasses:

- **`SDCChecks()`**: Main orchestration class
  - Stores risk appetite thresholds from config files
  - Maps check names to implementation methods (`check_to_method`): `MissingCheck`, `MinimumDoFCheck`, `AllSameValuesCheck`, `MinimumThresholdCheck`, `StatbarnDataCheck`, `NKCheck`, `PPercentCheck`, `PresenceOfLinkedTableCheck`, `RequiredZeroCheck` and `PresenceOfZeroCheck`
  - **Key methods**:
    - `get_sdctokens_for_analysis(statname)`: looks up the statbarn, risks, required checks, and common mitigations for an analysis from the ontology JSON files
    - `get_evidence_forall_analyses(analyses, model)`: collects the union of required evidence across requested analyses into an `SDCEvidence` instance
    - `run_checks_for_analysis(analysis_name, evidence, model)`: loops through applicable checks and returns a `ChecksResults` instance

- **`SDCEvidence`**: Dataclass for collected evidence
  - **`populate_from_list()`**: Builds evidence tables and calculates degrees of freedom
  - **`populate_dof()`**: Queries residual DoF from statsmodels (`get_statsmodel_dof`), lifelines (`get_lifelines_dof`), or `TableModelDetails` (`get_count_table() - 1`)
  - For regressions: Queries residual DoF and dependent/independent variable names
  - For tables: Generates counts and other interim tables via `TableModelDetails`

- **`ChecksResults`**: Dataclass holding check outcomes
  - Returns: status (pass/fail/review), summary message, masks/values for outcomes, and FAIR metadata (`fair_dict`)

- **`ManyChecksResults`**: Aggregates results across multiple analyses
  - Handles batch operations (e.g., crosstab with sum AND mean aggregations)
  - Exposes `get_overall_summary()`, `get_overall_status()`, `get_overall_fair()`, and `get_table_sdc()`

**3. Evidence & Checking Separation**

Unlike the old architecture where these happened together, now they're distinct phases. Federated mode serializes evidence for later processing without running checks locally. ACRO provides the evidence export; the aggregator and evidence import are outside this package.

**4. Support Modules**

- **`table_utils.py`**: Utilities for table redaction, risk collation, rounding, and query generation (moved from the bloated `acro_tables.py`)
- **`sdc_agg_funcs.py`**: SDC-specific aggregation functions used as evidence-gathering probes inside pandas crosstab/pivot_table calls, plus DoF helpers for statsmodels and lifelines
- **`tablemodeldetails.py`**: Concrete class providing a unified interface for all table-based analyses
- **`ontology_handler.py`**: Pre-release utility that generates the JSON lookup tables (`analyses.json`, `checks.json`, `statbarns.json`, `risks.json`) from the formal ontology
- **`utils.py`**: Shared session utilities used by `acro_tables.py`, `acro_regression.py`, `tablemodeldetails.py`, and `table_utils.py`, including `get_command()`, `get_catdtype()`, `is_blocked_extension()`, `get_unique_artefact_filename()`, `prettify_table_string()`, and `ALLOWED_MITIGATIONS`

---

## Some More Detail on Process Flow

### Table Analysis Request

`Tables` supports three mitigation modes: no mitigation, record-level suppression, and rounding. Suppression is also available through the backward-compatible `suppress` property.

For `crosstab()` and `pivot_table()`, ACRO normalizes the requested dimensions, then uses `TableModelDetails` to preserve dimension metadata and generate the requested output. It gathers the evidence required by the ontology-selected checks, runs those checks in standalone mode, and records the result. In federated mode, ACRO stores the evidence for export instead of running checks locally.

When suppression is needed, ACRO removes records contributing to disclosive cells and recomputes the table, preserving empty categories and recalculating margins. When rounding is selected, it rounds output values and recalculates margins to keep displayed totals consistent.

### Plot and Survival Analysis Requests

`hist()`, `pie()`, and `surv_func()` use the same evidence and check pipeline as table analyses. Plot output paths are checked and generated safely. Survival output applies its event-count protection when suppression is enabled.

### Regression Analysis Request

Regression wrappers collect the model evidence, including residual degrees of freedom and variable metadata, then run checks locally or store evidence for federation. ACRO records the model summaries and check results in standalone mode.

---

## Features Built

### Core Architecture Components

- Ontology-driven check selection via pre-generated JSON lookup tables (`analyses.json`, `checks.json`, `statbarns.json`, `risks.json`)
- `TableModelDetails` concrete class unifying all table-based analyses (`crosstab`, `pivot_table`, `hist`, `pie`, `surv_func`)
- `SDCChecks` / `SDCEvidence` / `ChecksResults` / `ManyChecksResults` dataclass pipeline
- Separated evidence collection and check execution phases
- Federated mode: evidence manifest and CSV export for later processing. ACRO does not implement evidence import or aggregation.

### Data Processing Features

- `dropna=False` enforced on the `crosstab` and `pivot_table` calls to preserve dimension values
- `CategoricalDtype` preservation through redaction cycles (via `utils.get_catdtype()`)
- Record-level redaction (remove disclosive records, re-run aggregation) replacing suppression masks
- Correct marginal-total recomputation for means, medians, and other non-additive aggregations
- Rounding mitigation with consistent margin recomputation (`round_table`, `append_rounded_margins`)
- Survival analysis rounding via `_rounded_survival_table(survival_table)` accumulates events until the running count of deaths/censorings reaches `SURVIVAL_THRESHOLD = 10`, then reports the batch total; prevents disclosure of small event counts in Kaplan-Meier outputs

### Integration & Usability Features

- `axis_to_list` / `list_to_list_of_series`: uniform input normalisation for pandas crosstab
- `aggfunc_to_strings` + `AGGFUNC_TO_TYPE` mapping: bridges pandas aggfunc strings to ontology analysis-type names
- `add_constant`: statsmodels helper exposed through the ACRO API
- `get_summary_dataframes`: statsmodels `SimpleTable` -> pandas DataFrame conversion for output storage
- `get_variable_type_dict` / `get_lifelines_variable_type_dict` / `TableModelDetails.get_variable_type_dict`: FAIR metadata extraction for regression and table/plot outputs
- `utils.get_command`, `utils.is_blocked_extension`, `utils.get_unique_artefact_filename`: call-stack capture and safe artifact file handling

### Testing & Validation Infrastructure

- `test_ontology_handling.py`: tests ontology parsing and generation of lookup data
- `test_sdcchecks.py`: tests evidence collection, analysis/check selection, and disclosure checks
- `test_sdc_agg_funcs.py`: tests aggregation probes and degrees-of-freedom helpers
- `test_federated.py` and `test_session_management.py`: test evidence export and serialization
- `test_table_model_details.py` and `test_table_utils.py`: test table evidence, redaction, rounding, and mask handling

### Developer Experience Features

- `_process_table_output` shared method eliminates duplication between `crosstab` and `pivot_table`
- `_process_analysis_output` shared method eliminates duplication between `hist` and `pie`
- `_process_output` shared method eliminates duplication across all regression wrappers
- `get_debugging_table_analysis`: structured debug string for all check results, masks, and FAIR dicts

### Backward Compatibility & Migration

- `suppress` property retained as alias for `mitigation="suppress"`
- `AGGFUNC` module-level alias retained for code that imported it directly from `acro_tables`
- `show_suppressed` parameter accepted (and ignored) in `crosstab` for backward compatibility
- `dropna` parameter accepted (and ignored) in `crosstab` and `pivot_table` for backward compatibility; `dropna=False` is always applied internally

---

## Test Architecture and Coverage

The ontology and disclosure-control design is tested across several modules. test_sdcchecks.py is one part of the coverage, not the sole ontology test.

| Test module | Coverage relevant to the design |
|---|---|
| test/test_ontology_handling.py | Ontology graph parsing, ontology helper functions, expected ontology entries, and generation of analysis, statbarn, risk, and check lookup data. |
| test/test_sdcchecks.py | SDCEvidence population, ontology-based check selection, evidence collection, individual disclosure checks, and combined results. |
| test/test_sdc_agg_funcs.py | Aggregation probes and degrees-of-freedom helpers used to create evidence. |
| test/test_federated.py | Federated mode, evidence storage for table and regression outputs, and evidence bundle export. |
| test/test_session_management.py | Session result handling and serialization, including evidence manifest content. |
| test/test_table_model_details.py and test/test_table_utils.py | Table dimensions, evidence tables, redaction, masks, rounding, and risk utilities. |
| test/test_tables.py and test/test_tables_syntheticdata.py | Table analysis workflows and synthetic table cases. |
| test/test_regressions.py | Regression wrappers and end-to-end processing. |
| test/test_plots.py | Histogram, pie, and survival analysis behavior. |
| test/test_utils.py and test/test_summary.py | Shared utility behavior and session summary generation. |
| test/test_stata_interface.py and test/test_stata17_interface.py | Stata parsing and integration paths. |

This list describes test responsibilities. It does not claim every source line is covered. Coverage percentages should come from an actual coverage run.

## Internal Function Reference

This section lists the functions that define the main execution paths. It is a focused design reference, not a copy of every source docstring.

| Function and module | Responsibility | Key parameters | Return value | Main dependencies |
|---|---|---|---|---|
| ACRO.__init__ in acro/acro.py | Loads config and initializes shared records, SDCChecks, mitigation, and execution mode. | config, suppress, mitigation, round_base, federated. | None; initializes session state. | Tables, Regression, YAML config, Records, SDCChecks. |
| ACRO.finalise in acro/acro.py | Writes normal results or federated evidence and config files. | path, ext, interactive. | Records, or None if destination exists. | Records serialization and JSON. |
| Tables.crosstab in acro/acro_tables.py | Computes a cross-tabulation and routes it through shared table processing. | index, columns, values, rownames, colnames, aggfunc, margins, margins_name, dropna, normalize, show_suppressed. | pandas DataFrame. | pandas, axis_to_list, TableModelDetails, SDCChecks, table_utils. |
| Tables.pivot_table in acro/acro_tables.py | Computes a pivot table and routes it through shared table processing. | data, values, index, columns, aggfunc, fill_value, margins, dropna, margins_name, observed, sort, kwargs. | pandas DataFrame. | pandas, TableModelDetails, SDCChecks, table_utils. |
| Tables._process_table_output in acro/acro_tables.py | Shares evidence collection, standalone checks or federated storage, mitigation, and record creation for crosstab and pivot table. | method, command, table, model_details, aggfunc, margins, margins_name, get_redacted_func. | Processed pandas DataFrame. | SDCChecks, SDCEvidence, ManyChecksResults, table_utils, Records. |
| Tables._process_analysis_output in acro/acro_tables.py | Collects evidence and routes histogram and pie workflows to federated storage or standalone checking. | command, analysis_names, model_details. | Tuple of federated-mode boolean and ManyChecksResults. | SDCChecks, SDCEvidence, Records. |
| Tables.hist in acro/acro_tables.py | Creates a histogram and stores the plot output after evidence processing. | data, column, by_val, grid, xlabelsize, xrot, ylabelsize, yrot, axis, sharex, sharey, figsize, layout, bins, backend, legend, filename, kwargs. | File path string or None. | pandas, matplotlib, TableModelDetails, _process_analysis_output, Records. |
| Tables.pie in acro/acro_tables.py | Creates a pie chart from a categorical column and processes its evidence. | data, column, filename, kwargs. | File path string or None. | pandas, matplotlib, TableModelDetails, _process_analysis_output, Records. |
| Tables.surv_func in acro/acro_tables.py | Estimates a survival function, gathers Kaplan-Meier evidence, and checks locally or stores evidence for export. | time, status, output, entry, title, freq_weights, exog, bw_factor, filename. | DataFrame, result/path tuple, or None. | statsmodels, TableModelDetails, SDCChecks, survival helpers, Records. |
| Regression.ols and Regression.olsr in acro/acro_regression.py | Fit OLS using arrays or a formula, then collect evidence and process fitted results. | ols: endog, exog, missing, hasconst, kwargs. olsr: formula, data, subset, drop_cols, args, kwargs. | Statsmodels RegressionResultsWrapper. | statsmodels, SDCChecks, _process_output, Records. |
| Regression.logit, logitr, probit, and probitr in acro/acro_regression.py | Fit logit or probit models using arrays or formulas, then collect evidence and process results. | Array variants: endog, exog, missing, check_rank. Formula variants: formula, data, subset, drop_cols, args, kwargs. | Fitted statsmodels results wrapper. | statsmodels formula and model APIs, SDCChecks, _process_output, Records. |
| Regression._process_output in acro/acro_regression.py | Stores evidence in federated mode; otherwise runs checks and records model summaries. | method, command, analysis_name, evidence, model, results. | None; updates session state. | SDCChecks, statsmodels, Records, get_summary_dataframes. |
| SDCChecks.get_sdctokens_for_analysis in acro/sdcchecks.py | Resolves an analysis to its statbarn, risks, checks, and common mitigations. | statname. | Dictionary of SDC terms. | analyses.json, statbarns.json, risks.json. |
| SDCChecks.get_evidence_forall_analyses in acro/sdcchecks.py | Resolves evidence needed across analyses and populates an evidence object. | analyses, model. | SDCEvidence. | checks.json, risk appetite, SDCEvidence.populate_from_list. |
| SDCEvidence.populate_from_list in acro/sdcchecks.py | Collects requested interim tables and degrees-of-freedom evidence. | evidence_needed, model. | None; updates SDCEvidence. | TableModelDetails, sdc_agg_funcs, model attributes. |
| SDCChecks.run_checks_for_analysis in acro/sdcchecks.py | Runs the selected check implementations for one analysis. | analysis_name, evidence, model. | ChecksResults. | check_to_method, individual checks, evidence, lookup data. |
| get_redacted_table and get_redacted_pivottable in acro/table_utils.py | Find contributing records for disclosive cells, remove them, and recompute the table. | model, collated_assessment. | pandas DataFrame. | TableModelDetails, pandas, query and mask helpers. |
| Records.add in acro/record.py | Adds an output and its assessment metadata to the session. | status, output_type, properties, sdc, fair, command, summary, outcome, output, comments. | None; updates Records. | Record and in-memory record collection. |
| Records.finalise_evidence in acro/record.py | Writes evidence CSV files and creates the manifest returned for evidence.json. | path, evidence_store. | Manifest dictionary. | CSV serialization, tool metadata, package version. |

Use the source docstrings for detailed types and optional argument meanings. This reference names the execution points that developers are most likely to follow or extend.

## Execution Workflows

### Table workflows

Crosstab and pivot table construct TableModelDetails, compute the pandas table, and call _process_table_output. That method gathers evidence. Federated mode stores the evidence for export. Standalone mode runs the checks, applies configured mitigation when needed, and records the output.

~~~mermaid
sequenceDiagram
  participant Caller
  participant Tables
  participant Details as TableModelDetails
  participant SDC as SDCChecks and SDCEvidence
  participant Utilities as table_utils
  participant Records
  Caller->>Tables: crosstab(...) or pivot_table(...)
  Tables->>Details: create dimensions and metadata
  Tables->>Tables: compute pandas table
  Tables->>SDC: get_evidence_forall_analyses(...)
  alt Federated
    Tables->>Tables: store evidence for export
  else Standalone
    Tables->>SDC: run_checks_for_analysis(...)
    opt Mitigation is configured
      Tables->>Utilities: redact and recompute, or round
    end
    Tables->>Records: store output and assessment
  end
~~~

### Regression workflow

Regression methods fit a model, collect evidence, then call _process_output. In standalone mode that function runs checks and records summary tables. In federated mode it stores the evidence for export.

~~~mermaid
sequenceDiagram
  participant Caller
  participant Regression
  participant Statsmodels
  participant SDC as SDCChecks and SDCEvidence
  participant Records
  Caller->>Regression: ols, logit, probit, or formula variant
  Regression->>Statsmodels: fit model
  Regression->>SDC: get_evidence_forall_analyses(...)
  alt Federated
    Regression->>Regression: store evidence
  else Standalone
    Regression->>SDC: run_checks_for_analysis(...)
    Regression->>Records: store assessment and model summaries
  end
~~~

### Survival and visualisation workflows

surv_func has its own Kaplan-Meier evidence and output handling. It does not use _process_table_output. Histogram and pie methods use _process_analysis_output to collect evidence and choose the federated or standalone path. The plot file and its SDC evidence are separate outputs.

**Evidence/check boundary:** evidence collection ends when get_evidence_forall_analyses returns populated SDCEvidence. Disclosure checking begins when run_checks_for_analysis is called. Federated processing exports evidence without making that local check call.

## Shared Functionality

| Shared component | Reused by | Role |
|---|---|---|
| SDCChecks.get_evidence_forall_analyses and SDCEvidence | Tables, plots, survival, and regression where supported | Select and populate evidence requested by the ontology-derived check list. |
| SDCChecks.run_checks_for_analysis | Standalone analysis flows | Runs the selected checks and returns status, summary, and outcomes. |
| Records and Record | All stored outputs | Keep output and assessment metadata together and serialize it. |
| TableModelDetails | Crosstab, pivot table, and table-based evidence paths | Preserves dimensions and variable metadata and creates alternate evidence tables. |
| Tables._process_table_output | Crosstab and pivot table | Reuses evidence, check, mitigation, and record logic. |
| Tables._process_analysis_output | Histogram and pie | Reuses evidence and check routing for plotted outputs. |
| Regression._process_output | OLS, logit, and probit wrappers | Reuses model evidence, standalone checks, and regression record creation. |
| table_utils.py | Table paths | Reuses redaction, mask alignment, risk collation, rounding, and query helpers. |
| utils.py and sdc_agg_funcs.py | Multiple analysis paths | Reuses general data helpers and evidence aggregation functions. |

Crosstabs, pivot tables, and visualisations share evidence selection and check routing only when their analysis model can provide the required evidence. Their output creation and mitigation paths are not identical.

## Federated Evidence and Trusted Aggregator

### Current ACRO behavior

In federated mode, ACRO collects evidence and stores it in the session. ACRO.finalise writes evidence.json, the CSV files referenced by its manifest, and config.json. The manifest describes each output, its analysis names, variable types, degrees of freedom, and interim-table file references.

This is an export path, not aggregation. The existing load_records function loads standard ACRO results. ACRO does not currently import federated evidence bundles, combine evidence from several sites, or run a trusted aggregator service.

### Proposed aggregator boundary

A separate trusted aggregator could receive site bundles, validate their structure and compatibility, combine only compatible evidence, and coordinate checks on the combined evidence. ACRO's ontology mapping and check implementations are potential reuse points. The current bundle format does not provide import, cross-site validation, combination, or a multi-site assessment service. An adapter would need to turn validated combined evidence into the representation required by ACRO's checks.

~~~mermaid
flowchart LR
  S1[Site 1 data] --> A1[ACRO evidence export]
  S2[Site 2 data] --> A2[ACRO evidence export]
  S3[Site 3 data] --> A3[ACRO evidence export]
  A1 --> V[Separate aggregator validates bundles]
  A2 --> V
  A3 --> V
  V --> C[Combine compatible evidence]
  C --> R[Run agreed assessment]
  R --> O[Return aggregate result and assessment record]
~~~

Before implementation, participating teams need to agree the evidence schema and version policy, transfer and authentication process, site and analysis compatibility rules, statistic-specific combination formulas, overlap assumptions, failure and partial-submission behavior, ACRO adapter boundary, ownership, deployment, audit requirements, and returned result format.

Counts can be combined only when the cohort and counting definitions make that valid. Other statistics require their own combination rules. Evidence fields must not all be treated as additive counts.

## Extending ACRO

A new analysis should reuse an existing processing path when the output semantics and evidence requirements match.

- Define the output method and analysis name.
- Check whether the ontology-derived lookup data already identifies its statbarn, risks, checks, and evidence.
- Confirm that SDCEvidence can produce each required item. Add collection logic only for genuinely new evidence.
- Implement output-specific calculation in the appropriate module.
- Reuse _process_table_output for table-like analysis, _process_analysis_output for histogram or pie-like outputs, or Regression._process_output for model wrappers only when the existing behavior fits.
- Decide how the output is stored and serialized through Records.
- Confirm that a proposed mitigation preserves the meaning of the statistic after recomputation.
- Add tests for output construction, evidence collection, standalone checking, federated export, and serialization.

Adding an analysis name to ontology data does not by itself implement its calculation, evidence generation, checks, or output storage.

## Appendix A: Glossary

| Term | Meaning in this document |
|---|---|
| Statbarn | An ontology category used to group statistical disclosure risks. |
| Evidence | Values ACRO collects to support disclosure checks, such as cell counts or degrees of freedom. |
| Mitigation | A response to a disclosure concern, such as suppression or rounding. |
| Federated mode | ACRO mode that exports evidence for later processing and skips local disclosure checks. |
| Trusted aggregator | A proposed separate component that would validate and combine compatible evidence from participating sites. |

## Appendix B: Evidence Bundle Reference

| Item | Contents or role |
|---|---|
| evidence.json | Manifest with ACRO and tool version information and output entries describing analysis names, variable metadata, degrees of freedom, and evidence-file references. |
| Referenced CSV files | Interim evidence tables, and a degrees-of-freedom table when DoF is serialized as a table. |
| config.json | ACRO configuration used for the session. It is written alongside the bundle. |

ACRO writes this bundle but does not currently provide a function to import and combine bundles from multiple sites.
## References

- [PR #442: ACRO v1 design brief](https://github.com/AI-SDC/ACRO/pull/442)
- [ACRO architecture reference](https://github.com/AI-SDC/ACRO/blob/main/docs/source/user_guide/architecture.rst)
- [ACRO API documentation](https://github.com/AI-SDC/ACRO/blob/main/docs/source/api.rst)
- [Ontology handler](https://github.com/AI-SDC/ACRO/blob/main/acro/ontology_handler.py)
- [SDC checks and evidence](https://github.com/AI-SDC/ACRO/blob/main/acro/sdcchecks.py)
- [Table processing](https://github.com/AI-SDC/ACRO/blob/main/acro/acro_tables.py)
- [Regression processing](https://github.com/AI-SDC/ACRO/blob/main/acro/acro_regression.py)
- [Evidence serialization](https://github.com/AI-SDC/ACRO/blob/main/acro/record.py)
- [Test modules](https://github.com/AI-SDC/ACRO/tree/main/test)
