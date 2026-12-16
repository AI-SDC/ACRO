"""Plot tests: surv_func, histogram, pie chart (local and federated)."""

from __future__ import annotations

import os
import shutil

import numpy as np
import pandas as pd
import pytest
import statsmodels.api as sm

from acro import ACRO
from acro.acro_plots import Plots
from acro.acro_tables import _rounded_survival_table
from acro.record import Records

PATH: str = "RES_PYTEST"


def test_plot_init_defaults():
    """Test plots have mitigation='none' and suppress=False by default."""
    plots = Plots()
    assert plots.mitigation == "none"
    assert plots.suppress is False
    assert plots.federated is False
    assert plots._federated_evidence == {}


def test_plot_init_with_suppress_true():
    """Test suppress=True sets mitigation to 'suppress' and suppress to True."""
    plots = Plots(suppress=True)
    assert plots.mitigation == "suppress"
    assert plots.suppress is True


def test_mitigation_round(caplog):
    """Test mitigation=round."""
    plots = Plots(mitigation="round")

    assert plots.mitigation == "none"
    assert plots.suppress is False
    assert "only mitigation available for plots is 'suppress'" in caplog.text


def test_unknown_mitigation(caplog):
    """Test unknown mitigation."""
    plots = Plots(mitigation="delete")

    assert plots.mitigation == "none"
    assert plots.suppress is False
    assert "don't recognise the mitigation 'delete'" in caplog.text


def test_suppress_setter_toggles_mitigation():
    """Test setting suppress=True sets 'suppress'; setting suppress=False clears it to 'none'."""
    plots = Plots()

    plots.suppress = True
    assert plots.mitigation == "suppress"
    assert plots.suppress is True

    plots.suppress = False
    assert plots.mitigation == "none"
    assert plots.suppress is False


def test_suppress_false_keeps_non_suppress_mitigation():
    """Test setting suppress=False does not overwrite a mitigation that is not 'suppress'."""
    plots = Plots()
    plots._mitigation = "round"

    plots.suppress = False
    assert plots._mitigation == "round"
    assert plots.suppress is False


def create_mock_line_plot_data(
    repeats_per_year: dict[int, int] | int = 20, seed: int = 42
) -> pd.DataFrame:
    """Create a synthetic long DataFrame with year, category, and performance_score."""
    rng = np.random.default_rng(seed)
    years = [2020, 2021, 2022, 2023]
    categories = ["Engineering", "Marketing", "Sales"]
    base = pd.MultiIndex.from_product(
        [years, categories], names=["year", "category"]
    ).to_frame(index=False)

    if isinstance(repeats_per_year, int):
        df = base.loc[base.index.repeat(repeats_per_year)].reset_index(drop=True)
    else:
        row_repeats = base["year"].map(repeats_per_year)
        df = base.loc[base.index.repeat(row_repeats)].reset_index(drop=True)

    df["performance_score"] = rng.normal(loc=75, scale=10, size=len(df))
    return df


BASE_line_plot_DF = create_mock_line_plot_data(repeats_per_year=20, seed=42)


def create_mock_survival_data(seed: int = 42) -> pd.DataFrame:
    """Create mock survival data for testing.

    Parameters
    ----------
    seed : int, optional
        Random seed for reproducibility. Default is 42.

    Returns
    -------
    pd.DataFrame
        DataFrame with futime and death columns.
    """
    np.random.seed(seed)
    return pd.DataFrame(
        {
            "futime": np.random.exponential(100, 500),
            "death": np.random.binomial(1, 0.3, 500),
        }
    )


def test_surv_func(acro, cleanup_path):
    """Test survival tables and plots."""
    try:
        data = sm.datasets.get_rdataset("flchain", "survival").data
    except Exception:
        np.random.seed(42)
        data = pd.DataFrame(
            {
                "futime": np.random.exponential(100, 500),
                "death": np.random.binomial(1, 0.3, 500),
                "sex": np.random.choice(["F", "M"], 500),
            }
        )

    data = data.loc[data.sex == "F", :]
    _ = acro.surv_func(data.futime, data.death, output="table")
    output = acro.results.get_index(0)
    assert output.status in ["fail", "review"]
    assert "KaplanMeier" in output.summary

    filename = os.path.normpath("acro_artifacts/kaplan-meier_0.png")
    _ = acro.surv_func(data.futime, data.death, output="plot")
    assert os.path.exists(filename)
    acro.add_exception("output_0", "I need this")
    acro.add_exception("output_1", "Let me have it")

    foo = acro.surv_func(data.futime, data.death, output="something_else")
    assert foo is None

    results: Records = acro.finalise(path=PATH)
    output_1 = results.get_index(1)
    assert output_1.output == [filename]
    shutil.rmtree(PATH, ignore_errors=True)


def test_rounded_survival_table():
    """Test the rounded_survival_table function for survival analysis."""
    survival_table = pd.DataFrame(
        {
            "Surv prob": [1.0, 0.95, 0.90, 0.85, 0.80],
            "num at risk": [100, 95, 85, 75, 60],
            "num events": [0, 5, 10, 10, 15],
        }
    )
    result = _rounded_survival_table(survival_table.copy())
    assert "rounded_survival_fun" in result.columns
    assert len(result) == 5
    assert all(
        (result["rounded_survival_fun"] >= 0) & (result["rounded_survival_fun"] <= 1)
    )


def test_histogram_disclosive(acro, caplog):
    """Test a disclosive histogram under the new suppression workflow."""
    small_data = pd.DataFrame({"value": [1, 2, 3]})
    result = acro.hist(small_data, "value")

    # assert result == "" file is now produced but with all 1s
    acro.add_exception("output_0", "Let me have it")
    results: Records = acro.finalise(path=PATH)
    output_0 = results.get_index(0)

    assert (
        "Histogram will not be shown as the value column is disclosive." in caplog.text
    )
    assert output_0.status == "fail"
    assert output_0.output == [os.path.normpath(result)]
    shutil.rmtree(PATH, ignore_errors=True)


def test_histogram_non_disclosive(acro):
    """Test a non-disclosive histogram with a larger synthetic dataset."""
    rng = np.random.default_rng(42)
    data = pd.DataFrame({"value": rng.normal(size=2000)})

    result = acro.hist(data, "value", bins=5)

    assert result is not None
    assert os.path.exists(result)
    acro.add_exception("output_0", "Let me have it")
    results: Records = acro.finalise(path=PATH)
    output_0 = results.get_index(0)
    assert output_0.output == [os.path.normpath(result)]
    assert output_0.status == "pass"
    shutil.rmtree(PATH, ignore_errors=True)


def test_pie_disclosive(acro, caplog):
    """Test a disclosive pie chart."""
    mylist = (["A"] * 20) + (["B"] * 15) + (["C"] * 12) + (["D"] * 5)
    df = pd.DataFrame()
    df["grant_type"] = mylist
    df["dummy"] = np.ones(52)

    acro = ACRO()
    acro.enable_suppression()
    _ = acro.pie(df, "grant_type", filename="pie.png")
    # acro.add_exception("output_0", "Let me have it")
    results = acro.results  # results: Records = acro.finalise(path=PATH)
    output_0 = results.get_index(-1)
    summary = output_0.summary
    assert "Pie Chart Redacted" in summary, f"acro results is is {output_0}"
    assert (
        "Pie chart will not be shown as the grant_type column is disclosive."
        in caplog.text
    )
    assert output_0.status == "fail"
    shutil.rmtree(PATH, ignore_errors=True)
    shutil.rmtree("acro_artifacts", ignore_errors=True)


def test_pie_non_disclosive(data, acro):
    """Test a non-disclosive pie chart."""
    shutil.rmtree("acro_artifacts", ignore_errors=True)
    filename = os.path.normpath("acro_artifacts/pie_0.png")
    result = acro.pie(data, "grant_type", filename="pie.png")
    assert os.path.normpath(result) == filename
    assert os.path.exists(filename)
    acro.add_exception("output_0", "Let me have it")
    results: Records = acro.finalise(path=PATH)
    output_0 = results.get_index(0)
    assert output_0.output == [filename]
    assert output_0.status == "pass"
    shutil.rmtree(PATH, ignore_errors=True)


def test_store_federated_evidence_with_dataframe_dof():
    """_store_federated_evidence serialises DataFrame DoF to CSV string."""
    acro_obj = ACRO(federated=True)
    np.random.seed(42)
    mock_data = pd.DataFrame(
        {
            "futime": np.random.exponential(100, 300),
            "death": np.random.binomial(1, 0.3, 300),
            "sex": np.random.choice(["F", "M"], 300),
        }
    )
    mock_data = mock_data.loc[mock_data.sex == "F"]
    _ = acro_obj.surv_func(mock_data.futime, mock_data.death, output="table")
    entry = acro_obj._federated_evidence.get("output_0", {})
    dof_val = entry.get("dof")
    assert dof_val is not None
    assert isinstance(dof_val, str)
    assert "\n" in dof_val


def test_surv_func_federated_table():
    """Surv_func in federated mode with output='table' returns survival table."""
    acro_obj = ACRO(federated=True)
    mock_data = create_mock_survival_data()
    result = acro_obj.surv_func(mock_data.futime, mock_data.death, output="table")
    assert isinstance(result, pd.DataFrame)
    assert acro_obj.results.output_id == 1
    assert len(acro_obj.results.results) == 0


def test_surv_func_federated_plot_blocked_extension():
    """Surv_func federated with blocked extension returns None."""
    acro_obj = ACRO(federated=True)
    acro_obj.results.blocked_extensions = [".png"]
    mock_data = create_mock_survival_data()
    result = acro_obj.surv_func(
        mock_data.futime, mock_data.death, output="plot", filename="km.png"
    )
    assert result is None


def test_surv_func_federated_returns_none_for_unknown_output():
    """Surv_func federated with unknown output type returns None."""
    acro_obj = ACRO(federated=True)
    mock_data = create_mock_survival_data()
    result = acro_obj.surv_func(
        mock_data.futime, mock_data.death, output="something_unknown"
    )
    assert result is None


def test_surv_func_returns_none_for_unknown_output():
    """Surv_func local mode with unknown output type returns None."""
    acro_obj = ACRO(suppress=True)
    mock_data = create_mock_survival_data()
    result = acro_obj.surv_func(mock_data.futime, mock_data.death, output="invalid")
    assert result is None


def test_surv_func_suppress_plot_blocked_extension():
    """Surv_func with suppress=True, blocked extension returns None."""
    acro_obj = ACRO(suppress=True)
    acro_obj.results.blocked_extensions = [".png"]
    mock_data = create_mock_survival_data(seed=7)
    result = acro_obj.surv_func(
        mock_data.futime, mock_data.death, output="plot", filename="km.png"
    )
    assert result is None


def test_hist_federated_returns_none():
    """Hist() in federated mode stores evidence and returns None."""
    acro_obj = ACRO(federated=True)
    rng = np.random.default_rng(0)
    df = pd.DataFrame({"val": rng.normal(size=500)})
    result = acro_obj.hist(df, "val")
    assert result is None
    assert "output_0" in acro_obj._federated_evidence
    assert len(acro_obj.results.results) == 0


def test_hist_blocked_extension():
    """Hist() with a blocked extension returns None."""
    acro_obj = ACRO(suppress=True)
    acro_obj.results.blocked_extensions = [".png"]
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"val": rng.normal(size=500)})
    result = acro_obj.hist(df, "val", filename="histogram.png")
    assert result is None
    assert len(acro_obj.results.results) == 0


def test_hist_non_disclosive_no_suppress(data):
    """Hist() with suppress=False always records output."""
    acro_obj = ACRO(suppress=False)
    result = acro_obj.hist(data, "inc_grants", bins=10)
    output = acro_obj.results.get_index(0)
    assert output.output_type == "histogram"
    assert result is not None
    assert result != ""
    assert output.output == [os.path.normpath(result)]


def test_pie_federated_returns_none(data):
    """Pie() in federated mode stores evidence and returns None."""
    acro_obj = ACRO(federated=True)
    result = acro_obj.pie(data, "grant_type")
    assert result is None
    assert "output_0" in acro_obj._federated_evidence
    assert len(acro_obj.results.results) == 0


def test_pie_blocked_extension(data):
    """Pie() with a blocked extension returns None."""
    acro_obj = ACRO(suppress=True)
    acro_obj.results.blocked_extensions = [".png"]
    result = acro_obj.pie(data, "grant_type", filename="pie.png")
    assert result is None
    assert len(acro_obj.results.results) == 0


def test_pie_records_output_non_disclosive(data):
    """Pie() on non-disclosive data records output with correct type."""
    acro_obj = ACRO(suppress=False)
    acro_obj.pie(data, "grant_type")
    output = acro_obj.results.get_index(0)
    assert output.output_type == "pie chart"
    assert output.status in ("pass", "review")


def test_hist_federated_no_output_recorded(data):
    """Hist() federated gate: no result is added to results."""
    acro_obj = ACRO(federated=True)
    result = acro_obj.hist(data, "inc_grants", bins=5)
    assert result is None
    assert acro_obj.results.output_id == 1
    assert len(acro_obj.results.results) == 0


def test_surv_func_federated_plot_success():
    """Surv_func federated with valid plot output returns tuple with filename."""
    acro_obj = ACRO(federated=True)
    mock_data = create_mock_survival_data()
    result = acro_obj.surv_func(
        mock_data.futime, mock_data.death, output="plot", filename="km_test.png"
    )
    # Should return a tuple (None, filename) for federated plot
    assert isinstance(result, tuple)
    assert result[0] is None
    assert isinstance(result[1], str)
    assert "km_test" in result[1]
    assert result[1].endswith(".png")
    # Verify evidence was stored
    assert "output_0" in acro_obj._federated_evidence
    assert acro_obj.results.output_id == 1
    assert len(acro_obj.results.results) == 0


def test_surv_func_suppress_true_table_records_exception():
    """Surv_func with suppress=True and output='table' adds exception."""
    acro_obj = ACRO(suppress=True)
    mock_data = create_mock_survival_data()
    result = acro_obj.surv_func(mock_data.futime, mock_data.death, output="table")
    assert isinstance(result, pd.DataFrame)
    output = acro_obj.results.get_index(0)
    assert output.status == "review"
    assert "Events Reported" in output.exception


def test_hist_two_series(caplog):
    """Hist() with two columns returns None."""
    acro_obj = ACRO(suppress=False)
    twocol_data = pd.DataFrame({"valueA": [1, 2, 3], "valueB": [4, 5, 6]})
    result = acro_obj.hist(twocol_data, ["valueA", "valueB"])  # type: ignore[arg-type]
    assert (
        "Calculating histogram for more than one columns is not currently supported"
        in caplog.text
    )
    assert result is None
    assert len(acro_obj.results.results) == 0


def test_hist_empty_data(caplog):
    """Hist() with empty column returns None."""
    acro_obj2 = ACRO(suppress=False)
    empty_data = pd.DataFrame({"valueA": [None, None, None]})
    result = acro_obj2.hist(empty_data, "valueA")
    assert "is empty after dropping NaN." in caplog.text
    assert result is None


def test_line_chart_non_disclosive(acro, cleanup_path):
    """Test a non-disclosive line chart."""
    filename = os.path.normpath("acro_artifacts/line_0.png")

    result = acro.lineplot(BASE_line_plot_DF, "year", "performance_score")
    assert os.path.normpath(result) == filename

    results: Records = acro.finalise(path=PATH)
    output_0 = results.get_index(0)
    assert output_0.output == [filename]
    assert output_0.status == "pass"


@pytest.mark.parametrize("hue", [None, "category"])
def test_line_chart_disclosive(acro, cleanup_path, caplog, hue):
    """Test disclosive line charts with suppression enabled, with and without hue."""
    df = create_mock_line_plot_data(
        repeats_per_year={2020: 4, 2021: 1, 2022: 1, 2023: 10}, seed=42
    )

    _ = acro.lineplot(df, "year", "performance_score", hue=hue)
    output_0 = acro.results.get_index(-1)

    assert "Line chart partially redacted." in output_0.summary, (
        f"acro results is {output_0}"
    )
    assert (
        "Please note: missing markers or gaps along the x-axis"
        " indicate that data points failing disclosure control checks were"
        " redacted. The suppressed line plot joins neighbouring non-redacted points."
        in caplog.text
    )
    assert output_0.status == "review"


def test_line_chart_hue_style_size_non_disclosive(acro, cleanup_path):
    """Test lineplot with hue, style, and size together on non-disclosive data."""
    df = create_mock_line_plot_data(repeats_per_year=60, seed=42)
    df["region"] = np.tile(["UK", "EU"], len(df) // 2)
    df["tier"] = np.tile(["Junior", "Senior"], len(df) // 2)

    filename = os.path.normpath("acro_artifacts/line_0.png")
    acro.lineplot(
        df,
        x="year",
        y="performance_score",
        hue="category",
        style="region",
        size="tier",
    )

    results: Records = acro.finalise(path=PATH)
    output_0 = results.get_index(0)
    assert output_0.output == [filename]
    assert output_0.status == "pass"


def test_line_chart_hue_style_size_partially_disclosive(acro, cleanup_path, caplog):
    """Test lineplot with hue, style, and size where some combinations are disclosive."""
    df = create_mock_line_plot_data(
        repeats_per_year={2020: 60, 2021: 60, 2022: 2, 2023: 60},
        seed=42,
    )
    df["region"] = np.tile(["UK", "EU"], len(df) // 2)
    df["tier"] = np.tile(["Junior", "Senior"], len(df) // 2)

    acro.lineplot(
        df,
        x="year",
        y="performance_score",
        hue="category",
        style="region",
        size="tier",
    )
    output_0 = acro.results.get_index(-1)
    assert "Line chart partially redacted." in output_0.summary
    assert (
        "Please note: missing markers or gaps along the x-axis"
        " indicate that data points failing disclosure control checks were"
        " redacted. The suppressed line plot joins neighbouring non-redacted points."
        in caplog.text
    )
    assert output_0.status == "review"


def test_line_chart_estimator_none(acro, caplog):
    """Test line chart without estimator logs a warning and returns None."""
    result = acro.lineplot(
        BASE_line_plot_DF, "year", "performance_score", estimator=None
    )
    assert result is None
    assert (
        "ACRO lineplot does not support unaggregated points (estimator=None)"
        in caplog.text
    )


def test_line_chart_units(acro, caplog):
    """Test line chart with units logs a warning and returns None."""
    df = BASE_line_plot_DF.assign(unit_id=np.arange(len(BASE_line_plot_DF)) % 12)

    result = acro.lineplot(df, "year", "performance_score", units="unit_id")
    assert result is None
    assert "ACRO lineplot does not support `units`" in caplog.text


def test_line_chart_weights(acro, caplog):
    """Lineplot with weights logs a warning and returns None."""
    df = BASE_line_plot_DF.assign(weight=1.0)

    result = acro.lineplot(df, "year", "performance_score", weights="weight")
    assert result is None
    assert "ACRO lineplot does not currently support `weights`." in caplog.text


def test_line_chart_federated_returns_none():
    """Line() in federated mode stores evidence and returns None."""
    acro_obj = ACRO(federated=True)
    result = acro_obj.lineplot(BASE_line_plot_DF, "year", "performance_score")
    assert result is None
    assert "output_0" in acro_obj._federated_evidence
    assert len(acro_obj.results.results) == 0


def test_line_chart_blocked_extension():
    """Line() with a blocked extension returns None."""
    acro_obj = ACRO(suppress=True)
    acro_obj.results.blocked_extensions = [".png"]
    result = acro_obj.lineplot(
        BASE_line_plot_DF, "year", "performance_score", filename="line.png"
    )
    assert result is None
    assert len(acro_obj.results.results) == 0


def test_line_chart_records_output_non_disclosive():
    """Line() on non-disclosive data records output with correct type."""
    acro_obj = ACRO(suppress=False)
    acro_obj.lineplot(BASE_line_plot_DF, "year", "performance_score")
    output = acro_obj.results.get_index(0)
    assert output.output_type == "line plot"
    assert output.status in ("pass", "review")


def test_line_chart_wide_data(acro, caplog):
    """Test lineplot() with wide data logs a warning and returns None."""
    wide_df = BASE_line_plot_DF.pivot_table(
        index="year", columns="category", values="performance_score", aggfunc="mean"
    )
    wide_df = pd.DataFrame(
        np.tile(wide_df.values, (20, 1)),
        index=pd.Index(np.repeat(wide_df.index.to_numpy(), 20), name="year"),
        columns=wide_df.columns,
    )

    result = acro.lineplot(wide_df)
    assert result is None
    assert (
        "Each observation appears to represent a single row, which may indicate "
        "pre-aggregated or potentially disclosive data. If applicable, provide "
        "raw, unaggregated data in long format to support full SDC checks."
    ) in caplog.text


def test_bar_chart_non_disclosive(acro, cleanup_path):
    """Test a non-disclosive bar chart."""
    filename = os.path.normpath("acro_artifacts/bar_0.png")

    result = acro.barplot(BASE_line_plot_DF, "year", "performance_score")
    assert os.path.normpath(result) == filename

    results: Records = acro.finalise(path=PATH)
    output_0 = results.get_index(0)
    assert output_0.output == [filename]
    assert output_0.status == "pass"


@pytest.mark.parametrize("orient", ["v", "h"])
def test_bar_chart_orientation_non_disclosive(acro, cleanup_path, orient):
    """Test vertical and horizontal non-disclosive bar charts."""
    df = create_mock_line_plot_data(repeats_per_year=60, seed=42)
    x_col, y_col = (
        ("performance_score", "year")
        if orient == "h"
        else ("year", "performance_score")
    )

    result = acro.barplot(
        df,
        x=x_col,
        y=y_col,
        hue="category",
        orient=orient,
        filename=f"bar_{orient}.png",
    )
    assert result is not None
    output = acro.results.get_index(-1)
    assert output.output_type == "bar plot"


@pytest.mark.parametrize("hue", [None, "category"])
def test_bar_chart_disclosive(acro, cleanup_path, caplog, hue):
    """Test disclosive bar charts with suppression enabled, with and without hue."""
    df = create_mock_line_plot_data(
        repeats_per_year={2020: 4, 2021: 1, 2022: 1, 2023: 10}, seed=42
    )

    _ = acro.barplot(df, "year", "performance_score", hue=hue)
    output_0 = acro.results.get_index(-1)

    assert "Bar chart partially redacted." in output_0.summary
    assert (
        "Please note: gaps along the x-axis indicate that "
        "data points failing disclosure control checks were redacted." in caplog.text
    )
    assert output_0.status == "review"


@pytest.mark.parametrize("axis_kwarg", ["x", "y"])
def test_bar_chart_single_axis_numeric(acro, cleanup_path, axis_kwarg):
    """Test single-axis barplot with a numeric column."""
    df = create_mock_line_plot_data(repeats_per_year=60, seed=42)
    kwargs = {axis_kwarg: "performance_score"}

    result = acro.barplot(df, **kwargs, filename=f"bar_single_{axis_kwarg}.png")
    assert result is not None

    output = acro.results.get_index(-1)
    assert output.output_type == "bar plot"


def test_bar_chart_single_axis_categorical(acro, caplog):
    """Test single-axis barplot with categorical column."""
    df = create_mock_line_plot_data(repeats_per_year=60, seed=42)

    result = acro.barplot(df, x="category")
    assert result is None
    assert "barplot with a single axis requires a numeric column" in caplog.text


def test_is_horizontal_barplot_x_numeric_y_categorical(acro):
    """Test bar plot with Numeric x and non-numeric y and orient=None infers horizontal plot."""
    assert (
        acro._is_horizontal_barplot(
            data=BASE_line_plot_DF, x="performance_score", y="category", orient=None
        )
        is True
    )


def test_is_horizontal_barplot_y_numeric_x_categorical(acro):
    """Test bar plot with Numeric y and non-numeric x and orient=None infers vertical plot."""
    assert (
        acro._is_horizontal_barplot(
            data=BASE_line_plot_DF, x="category", y="performance_score", orient=None
        )
        is False
    )


def test_bar_chart_estimator_none(acro, caplog):
    """Test bar chart without estimator logs a warning and returns None."""
    result = acro.barplot(
        BASE_line_plot_DF, "year", "performance_score", estimator=None
    )
    assert result is None
    assert (
        "ACRO barplot does not support unaggregated points (estimator=None)"
        in caplog.text
    )


def test_bar_chart_weights(acro, caplog):
    """Barplot with weights logs a warning and returns None."""
    df = BASE_line_plot_DF.assign(weight=1.0)

    result = acro.barplot(df, "year", "performance_score", weights="weight")
    assert result is None
    assert "ACRO barplot does not currently support `weights`." in caplog.text


def test_bar_chart_federated_returns_none():
    """Barplot in federated mode stores evidence and returns None."""
    acro_obj = ACRO(federated=True)
    result = acro_obj.barplot(BASE_line_plot_DF, "year", "performance_score")
    assert result is None
    assert "output_0" in acro_obj._federated_evidence
    assert len(acro_obj.results.results) == 0


def test_bar_chart_blocked_extension():
    """Barplot with a blocked extension returns None."""
    acro_obj = ACRO(suppress=True)
    acro_obj.results.blocked_extensions = [".png"]
    result = acro_obj.barplot(
        BASE_line_plot_DF, "year", "performance_score", filename="bar.png"
    )
    assert result is None
    assert len(acro_obj.results.results) == 0
