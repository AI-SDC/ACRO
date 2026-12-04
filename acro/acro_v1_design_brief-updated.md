# Design Brief: Ontology-Driven ACRO

> **Status**: Complete refactoring to support federated statistical disclosure control with formal ontology alignment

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
7. [Test Coverage: test_sdcchecks.py](#test-coverage-table)
   - [Test Coverage Table](#test-coverage-table)
   - [Coverage Against Components](#test-coverage-against-system-components)
   - [Unit Test Coverage](#unit-test-coverage)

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
- Made federation with Trusted Aggregators impossible
- Both processes had to happen simultaneously in standalone mode

## Chosen Solution

The solution centers on **ontology-driven architecture** that separates concerns and enables federation:

### 1. Formal Ontology Integration

Code now reads domain knowledge on session initialization from the **statbarnsdc ontology** (w3id.org/statbarnsdc). This enables:
- Analysis types are specified by ontology reference, not hard-coded
- Automatically determines applicable statbarns (statistical disclosure categories), risks, checks, and mitigations
- All evidence collection and checking logic is ontology-aligned

Since TRE airlock procedures prevent on-the-fly web access, we provide `ontology_handler.py` that pre-generates four JSON lookup tables:
- **`analyses.json`**: Maps 20+ analysis types (OLS, GLM, Histogram, Crosstab, etc.) to their properties
- **`checks.json`**: Defines 8 ontology check types with evidence requirements (mapped alongside `MissingCheck` and `AllSameValuesCheck` in `sdcchecks.py`)
- **`statbarns.json`**: Risk categories and mitigation strategies per analysis type
- **`risks.json`**: Risk level definitions and severity mappings

These JSON files are included in releases and accessible within the TRE. This design decouples knowledge representation from code—when SDC protocols evolve, only the ontology and JSON files change.

### 2. Dimension Preservation

We now enforce `dropna=False` on the `crosstab` and `pivot_table` calls ACRO makes (including the evidence-gathering calls in `table_utils.py`), preventing loss of dimension values when cells are empty. This combined with `CategoricalDtype` means sparse combinations survive redaction.

### 3. Record-Level Redaction

Instead of applying suppression masks, we:
1. Identify records in disclosive cells
2. Remove those records
3. Re-run the table creation process

This leverages pandas' native computation to correctly recalculate marginal totals automatically—no manual marginal recalculation needed for means, medians, or other aggregation functions.

### 4. Separated Evidence & Checking

Evidence collection and logical testing are now separate operations:
- **Evidence collection**: Gathers data needed for checks (counts, DoF, etc.)
- **Logical testing**: Applies decision rules to evidence

This separation enables federation with Trusted Aggregators: evidence can be sent to an aggregator for checking, while standalone mode uses both steps sequentially.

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
      TheEvidence2@{ shape: bow-rect, label: "SDCEvidence instance." } -->K1{Using trusted aggregator?};
      K1 -- YES --> K2[output to aggregator];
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

**1. TableModelDetails** — Standardized Interface for Tables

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

**2. SDCChecks Class** — Risk Assessment Orchestration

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

Unlike the old architecture where these happened together, now they're distinct phases. This is what enables the federated mode: evidence can be serialised and sent to a Trusted Aggregator without running checks locally.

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
- Federated mode: evidence serialisation to JSON for Trusted Aggregator workflows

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

- `test_sdcchecks.py`: tests covering `SDCEvidence`, `SDCChecks`, and ontology-driven integration
- `test_table_utils.py`: tests for redaction helpers, query generation, rounding, and mask alignment
- `test_sdc_agg_funcs.py`: tests for all SDC-specific aggregation probes and DoF helpers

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

### Test Coverage Table

> **Note**: A corresponding unit test file exists for each source file in the codebase. The table below highlights key infrastructure and integration tests; unit tests exist per source file while regression and table test suites effectively act as integration tests for end-to-end workflows.

| # | Test Name | Category | What It Tests | What It Covers | Lines | Status |
|---|-----------|----------|---------------|----------------|-------|--------|
| 1 | `test_sdcevidence_populate_dof_else_branch` | Infrastructure | Fallback behavior for unknown model types | SDCEvidence.populate_dof() defensive programming | sdcchecks.py | Pass |
| 2 | `test_get_table_sdc_duplicate_check_skipped` | Infrastructure | Deduplication across multiple analyses | get_table_sdc() deduplication | sdcchecks.py | Pass |
| 3 | `test_get_table_sdc_minimumdofcheck_pass` | Infrastructure | DoF calculation for regressions | MinimumDoFCheck for OLS, DoF = 807 calculation, pass status | sdcchecks.py | Pass |
| 4 | `test_sdcevidence_populate_from_list_tablemodel` | Infrastructure | Evidence collection mechanism | SDCEvidence.populate_from_list(), count_table in interim_tables, DoF DataFrame | SDCEvidence class | Pass |
| 5 | `test_check_min_threshold_array_non_hist` | Infrastructure | Non-histogram array type handling | check_min_threshold() for array types, graceful handling | sdcchecks.py method | Pass |
| 6 | `test_manual_check_unknown_model_type` | Infrastructure | Error handling for unknown model types | manual_check() validation, "insufficient" error message | sdcchecks.py method | Pass |
| 7 | `test_check_nk_dominance_with_negatives` | Infrastructure | Negative value handling in NK-rule | check_nk_dominance() negative value detection | sdcchecks.py | Pass |
| 8 | `test_check_ppercent_with_negatives` | Infrastructure | Negative value handling in p-ratio | check_ppercent_dominance() negative value detection | sdcchecks.py method | Pass |
| 9 | `test_check_presence_of_zero_disclosive` | Infrastructure | Zero cell detection & flagging | PresenceOfZeroCheck instantiation, zeros_are_disclosive setting, sdc["cells"] | sdcchecks.py method | Pass |
| 10 | `test_check_ppercent_dominance_violation` | Integration | P-ratio check identifies extreme dominance (20:1 ratio) | PPercentCheck end-to-end, status="review"/"fail", "p-ratio" in summary | ACRO API pipeline | Pass |
| 11 | `test_check_ppercent_normal_pass` | Integration | P-ratio check passes balanced data | PPercentCheck false-positive prevention, "p-ratio" NOT in summary | ACRO API pipeline | Pass |
| 12 | `test_check_ppercent_single_element` | Integration | P-ratio handles minimal data (1 row) | PPercentCheck edge case, threshold violation detection | ACRO API pipeline | Pass |
| 13 | `test_check_nk_dominance_violation` | Integration | NK-rule identifies high concentration (100:1 ratio) | NKCheck end-to-end, status="review"/"fail", "nk-rule" in summary | ACRO API pipeline | Pass |
| 14 | `test_check_nk_pass` | Integration | NK-rule passes balanced data | NKCheck false-positive prevention, "nk-rule" NOT in summary | ACRO API pipeline | Pass |
| 15 | `test_check_min_threshold_below_threshold` | Integration | Threshold detects insufficient contributors (5 < 10) | MinimumThresholdCheck, status="fail" for low counts, "MinimumThresholdCheck" in summary | ACRO API pipeline | Pass |
| 16 | `test_check_min_threshold_array_hist_pass` | Infrastructure | Histogram with enough records per bin (200 values, 5 bins) | check_min_threshold() for histogram arrays, status="pass" | sdcchecks.py method | Pass |
| 17 | `test_check_min_threshold_array_hist_fail` | Infrastructure | Histogram with too few records per bin (200 values, 10 bins) | check_min_threshold() for histogram arrays, status="fail" | sdcchecks.py method | Pass |

### Test Coverage Against System Components

| Component | Tests Covering It | Purpose |
|-----------|------------------|---------|
| **SDCEvidence** | 1, 2, 3, 4 | Evidence collection, DoF calculation, deduplication |
| **ManyChecksResults.get_table_sdc()** | 2, 3 | Check deduplication, DoF validation |
| **PPercentCheck** | 10, 11, 12 | P-ratio violation, pass, single element |
| **NKCheck** | 13, 14 | Concentration violation, pass |
| **MinimumThresholdCheck** | 5, 15, 16, 17 | Non-histogram array, below threshold, histogram pass and fail |
| **Negative Values Handling** | 7, 8 | Both p-ratio and NK-rule with negatives |
| **Zero Values Handling** | 9 | Zero cell detection and flagging |
| **Error Messages** | 6 | "insufficient" for unknown model types |
| **ACRO API Integration** | 10-15 | End-to-end workflows, crosstab() pipeline |

### Unit Test Coverage

- `test/test_plots.py`: covers `hist()`, `surv_func()`, and `pie()` in `acro_tables.py`
- `test/test_sdc_agg_funcs.py`: covers `sdc_agg_funcs.py`
- `test/test_sdcchecks.py`: covers `sdcchecks.py`
- `test/test_session_management.py` and `test/test_federated.py`: cover `acro.py`
- `test/test_ontology_handling.py`: covers `ontology_handler.py`
- `test/test_table_model_details.py`: covers `tablemodeldetails.py`
- `test/test_table_utils.py`: covers `table_utils.py` (remaining hierarchical table branches covered by integration tests)
- `test/test_stata_interface.py` and `test/test_stata17_interface.py`: cover `acro_stata_parser.py`
- `test/test_regressions.py`: provides integration testing and orchestration
- `test/test_tables.py`: provides integration testing and orchestration
