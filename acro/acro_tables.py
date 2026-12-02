"""ACRO: Tables functions."""

from __future__ import annotations

import logging
import os
from inspect import stack
from typing import Any

import numpy as np
import pandas as pd
import seaborn as sns
import statsmodels.api as sm
from matplotlib import pyplot as plt
from pandas import DataFrame

from . import utils
from .record import Records
from .sdc_agg_funcs import agg_mode
from .sdcchecks import ManyChecksResults, SDCChecks, SDCEvidence
from .table_utils import (
    AGGFUNC_TO_TYPE,
    aggfunc_to_strings,
    append_rounded_margins,
    axis_to_list,
    collate_risk_assessments,
    get_debugging_table_analysis,
    get_redacted_pivottable,
    get_redacted_table,
    round_table,
)
from .tablemodeldetails import TableModelDetails
from .utils import ALLOWED_MITIGATIONS

logger = logging.getLogger("acro")

SURVIVAL_THRESHOLD: int = 10

SAFE_ROUND_BASE: int = 5


_ALLOWED_MITIGATIONS = ALLOWED_MITIGATIONS
AGGFUNC = AGGFUNC_TO_TYPE  # Alias for backwards compatibility


class Tables:
    """Creates tabular data.

    Attributes
    ----------
    mitigation : str
        The disclosure-control strategy applied to outputs, one of ``"none"``,
        ``"suppress"``, ``"round"``.
    round_base : int
        The base to round to when ``mitigation == "round"``. Must be a positive integer.
    suppress : bool
        Backward-compatible alias. ``True`` is equivalent to
        ``mitigation == "suppress"``.
    """

    def __init__(
        self,
        suppress: bool = False,
        mitigation: str | None = None,
    ) -> None:
        """Initialise a Tables instance with the chosen mitigation strategy."""
        self._mitigation: str = "none"
        self._round_base: int = SAFE_ROUND_BASE
        if mitigation is None:
            mitigation = "suppress" if suppress else "none"
        self.mitigation = mitigation
        self.results: Records = Records()
        self.sdc_checks = SDCChecks({})
        self.federated: bool = False
        self._federated_evidence: dict = {}

    def _store_federated_evidence(
        self,
        uid: str,
        command: str,
        analysis_names: list,
        evidence: SDCEvidence,
    ) -> None:
        """Accumulate evidence for a single output when running in federated mode.

        Parameters
        ----------
        uid : str
            The output identifier that will be written to evidence.json
            (e.g. ``"output_0"``).
        command : str
            The researcher's original command string (for traceability).
        analysis_names : list[str]
            Names of the analyses performed (e.g. ``["FrequencyTable"]``).
        evidence : SDCEvidence
            The collected evidence object to serialise.
        """
        tables: dict[str, str] = {}
        for name, df in evidence.interim_tables.items():
            tables[name] = df.to_csv()

        dof_val = None
        if evidence.dof is not None:
            dof_val = (
                evidence.dof.to_csv()
                if isinstance(evidence.dof, pd.DataFrame)
                else evidence.dof
            )

        self._federated_evidence[uid] = {
            "command": command,
            "analysis_names": analysis_names,
            "variable_types": evidence.variable_type_dict,
            "dof": dof_val,
            "interim_tables": tables,
        }

    @property
    def mitigation(self) -> str:
        """Return the current mitigation strategy."""
        return self._mitigation

    @mitigation.setter
    def mitigation(self, value: str) -> None:
        if value not in ALLOWED_MITIGATIONS:
            logger.info(
                "Sorry, I don't recognise the mitigation %r. "
                "It should be one of %s. You can turn them on later using "
                "enable_suppression() or enable_rounding(). "
                "For now I am proceeding with no mitigation.",
                value,
                sorted(ALLOWED_MITIGATIONS),
            )
            self._mitigation = "none"
            return
        self._mitigation = value

    @property
    def round_base(self) -> int:
        """Return the base used by the ``round`` mitigation strategy."""
        return self._round_base

    @round_base.setter
    def round_base(self, value: int) -> None:
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            logger.info(
                "round_base must be a positive integer, got %r. "
                "Falling back to the default value of %d.",
                value,
                SAFE_ROUND_BASE,
            )
            self._round_base = SAFE_ROUND_BASE
            return
        self._round_base = value

    @property
    def suppress(self) -> bool:
        """Return True iff the active mitigation strategy is 'suppress'."""
        return self._mitigation == "suppress"

    @suppress.setter
    def suppress(self, value: bool) -> None:
        if value:
            self._mitigation = "suppress"
        elif self._mitigation == "suppress":
            self._mitigation = "none"
        elif self._mitigation == "round":
            logger.info(
                "Setting suppress=False had no effect because mitigation is "
                "currently 'round'. Use disable_rounding() to turn off rounding."
            )

    def _record_table_output(
        self,
        method: str,
        status: str,
        sdc: dict,
        fair: dict,
        command: str,
        summary: str,
        outcome: DataFrame,
        table: DataFrame,
        comments: list[str],
    ) -> None:
        """Record a table output and attach any mitigation exception note."""
        properties: dict[str, Any] = {
            "method": method,
            "mitigation": self._mitigation,
        }
        if self._mitigation == "round":
            properties["round_base"] = self._round_base
        self.results.add(
            status=status,
            output_type="table",
            properties=properties,
            sdc=sdc,
            fair=fair,
            command=command,
            summary=summary,
            outcome=outcome,
            output=[table],
            comments=comments,
        )
        if self._mitigation == "suppress":
            just_added = f"output_{self.results.output_id - 1}"
            self.results.add_exception(
                just_added, "Suppression automatically applied where needed"
            )
            self.results.results[just_added].status = "review"
            logger.info("Status changed to review after applying suppression")

        elif self._mitigation == "round":
            just_added = f"output_{self.results.output_id - 1}"
            self.results.add_exception(
                just_added,
                f"Rounding automatically applied to nearest {self._round_base}",
            )
            self.results.results[just_added].status = "review"
            logger.info("Status changed to review after applying rounding")

    def _process_table_output(
        self,
        method: str,
        command: str,
        table: DataFrame,
        model_details: TableModelDetails,
        aggfunc: str | list[str] | None,
        margins: bool,
        margins_name: str,
        get_redacted_func,
    ) -> DataFrame:
        """Process table output in federated or standalone mode.

        Consolidates common logic for crosstab and pivot_table to eliminate
        code duplication. Handles SDC checks, mitigation, and output recording.

        Parameters
        ----------
        method : str
            Table method name, e.g. "crosstab" or "pivot_table".
        command : str
            The command string captured from the call stack.
        table : DataFrame
            The computed table.
        model_details : TableModelDetails
            The model details for this table.
        aggfunc : str | list[str] | None
            The aggregation function(s) applied.
        margins : bool
            Whether margins were computed.
        margins_name : str
            Name of the margins row/column.
        get_redacted_func : callable
            Function to redact the table (get_redacted_table or
            get_redacted_pivottable).

        Returns
        -------
        DataFrame
            The processed table (possibly modified by mitigation).
        """
        analysis_names: list[str] = aggfunc_to_strings(aggfunc)
        evidence: SDCEvidence = self.sdc_checks.get_evidence_forall_analyses(
            analysis_names, model_details
        )

        if self.federated:
            uid = f"output_{self.results.output_id}"
            self._store_federated_evidence(uid, command, analysis_names, evidence)
            self.results.output_id += 1
            return table

        collatedres = ManyChecksResults()
        for analysis in analysis_names:
            collatedres.allchecksresults[analysis] = (
                self.sdc_checks.run_checks_for_analysis(
                    analysis, evidence, model_details
                )
            )

        logger.debug(get_debugging_table_analysis(collatedres.allchecksresults))

        collated_assessment = collate_risk_assessments(
            table, collatedres.allchecksresults
        )

        fair_dict = collatedres.get_overall_fair()
        fair_dict.update(model_details.get_variable_type_dict())

        recompute_margins = margins and self._mitigation == "round"

        if self.suppress:
            table = get_redacted_func(model_details, collated_assessment)
        elif self._mitigation == "round":
            table = round_table(table, self._round_base)
            if recompute_margins:
                table = append_rounded_margins(
                    table, aggfunc, margins_name, self._round_base
                )

        self._record_table_output(
            method=method,
            status=collatedres.get_overall_status(),
            sdc=collatedres.get_table_sdc(),
            fair=fair_dict,
            command=command,
            summary=collatedres.get_overall_summary(),
            outcome=collated_assessment,
            table=table,
            comments=[],
        )

        return table

    def _process_analysis_output(
        self,
        command: str,
        analysis_names: list[str],
        model_details: TableModelDetails,
    ) -> tuple[bool, ManyChecksResults]:
        """Process analysis output in federated or standalone mode.

        Consolidates common logic for hist() and pie() to eliminate code
        duplication. Gets evidence and either stores it (federated) or
        runs checks (standalone).

        Parameters
        ----------
        command : str
            The command string captured from the call stack.
        analysis_names : list[str]
            Names of analyses being performed.
        model_details : TableModelDetails
            The model details for this analysis.

        Returns
        -------
        tuple[bool, ManyChecksResults]
            (is_federated, collated_results) where is_federated indicates whether
            we're in federated mode, and collated_results contains check results
            if standalone (empty if federated).
        """
        evidence: SDCEvidence = self.sdc_checks.get_evidence_forall_analyses(
            analysis_names, model_details
        )

        if self.federated:
            uid = f"output_{self.results.output_id}"
            self._store_federated_evidence(uid, command, analysis_names, evidence)
            self.results.output_id += 1
            return True, ManyChecksResults()

        collatedres = ManyChecksResults()
        for analysis in analysis_names:
            collatedres.allchecksresults[analysis] = (
                self.sdc_checks.run_checks_for_analysis(
                    analysis, evidence, model_details
                )
            )

        return False, collatedres

    def crosstab(  # pylint: disable=too-many-arguments,too-many-locals,too-complex
        self,
        index: Any,
        columns: Any,
        values: Any = None,
        rownames: Any = None,
        colnames: Any = None,
        aggfunc: str | list[str] | None = None,
        margins: bool = False,
        margins_name: str = "All",
        dropna: bool = True,
        normalize: bool | str = False,
        show_suppressed: bool = False,
    ) -> DataFrame:
        """Compute a simple cross tabulation of two (or more) factors.

        By default, computes a frequency table of the factors unless an array of
        values and an aggregation function are passed.

        Parameters
        ----------
        index : array-like, Series, or list of arrays/Series
            Values to group by in the rows.
        columns : array-like, Series, or list of arrays/Series
            Values to group by in the columns.
        values : array-like, optional
            Array of values to aggregate according to the factors.
            Requires `aggfunc` be specified.
        rownames : sequence, default None
            If passed, must match number of row arrays passed.
        colnames : sequence, default None
            If passed, must match number of column arrays passed.
        aggfunc : str, optional
            If specified, requires `values` be specified as well.
        margins : bool, default False
            Add row/column margins (subtotals).
        margins_name : str, default 'All'
            Name of the row/column that will contain the totals
            when margins is True.
        dropna : bool, default True
            Do not include columns whose entries are all NaN.
            THIS IS FORCED TO BE FALSE for SDC reasons
        normalize : bool, {'all', 'index', 'columns'}, or {0,1}, default False
            Normalize by dividing all values by the sum of values.
            - If passed 'all' or `True`, will normalize over all values.
            - If passed 'index' will normalize over each row.
            - If passed 'columns' will normalize over each column.
            - If margins is `True`, will also normalize margin values.
        show_suppressed : bool. default False
            Deprecated in v.10, only present for backwards compatibility
            how the totals are being calculated when the suppression is true

        Returns
        -------
        DataFrame
            Cross tabulation of the data.
        """
        logger.debug("crosstab()")
        command: str = utils.get_command("crosstab()", stack())
        _ = show_suppressed  # hide complaint about unused legacy variable
        _ = dropna  # hide complaint about unused param

        index = axis_to_list(index, prefix="row")
        columns = axis_to_list(columns, prefix="col")

        if aggfunc is not None:
            if values is None or (
                isinstance(values, list) and len(values) != len(index[0])
            ):
                raise ValueError(
                    "If you pass an aggregation function to crosstab "
                    "you must also specify a single values column "
                    "to aggregate over."
                )

        if values is None or isinstance(values, pd.Series):
            pass
        elif isinstance(values, np.ndarray):
            values = (
                pd.Series(values) if len(values.shape) == 1 else pd.Series(values[:, 0])
            )
        else:
            values = pd.Series(values)
        if values is not None and values.name is None:
            values.name = "dependent_var"

        if rownames is not None:
            if len(rownames) == len(index):
                for idx, series in enumerate(index):
                    series.name = rownames[idx]
        if colnames is not None:
            if len(colnames) == len(columns):
                for idx, series in enumerate(columns):
                    series.name = colnames[idx]

        recompute_margins = margins and self._mitigation == "round"
        pandas_margins = False if recompute_margins else margins

        args = (index, columns)
        kwargs = {
            "values": values,
            "rownames": rownames,
            "colnames": colnames,
            "aggfunc": aggfunc,
            "margins": pandas_margins,
            "margins_name": margins_name,
            "dropna": False,
            "normalize": normalize,
        }
        if aggfunc == "mode":
            aggfunc = "agg_mode"
            kwargs["aggfunc"] = agg_mode

        model_details = TableModelDetails(
            index=index,
            columns=columns,
            values=kwargs["values"],
            thekwargs=kwargs,
            risk_appetite=self.sdc_checks.risk_appetite,
            command="crosstab",
        )

        table: DataFrame = pd.crosstab(*args, **kwargs)

        return self._process_table_output(
            method="crosstab",
            command=command,
            table=table,
            model_details=model_details,
            aggfunc=aggfunc,
            margins=margins,
            margins_name=margins_name,
            get_redacted_func=get_redacted_table,
        )

    def pivot_table(
        self,
        data: DataFrame,
        values: Any = None,
        index: Any = None,
        columns: Any = None,
        aggfunc: str | list[str] = "mean",
        fill_value: Any = None,
        margins: bool = False,
        dropna: bool = True,
        margins_name: str = "All",
        observed: bool = False,
        sort: bool = True,
        **kwargs: dict,
    ) -> DataFrame:
        """Create a spreadsheet-style pivot table as a DataFrame.

        The levels in the pivot table will be stored in MultiIndex objects
        (hierarchical indexes) on the index and columns of the result
        DataFrame.

        To provide consistent behaviour with different aggregation functions,
        'empty' rows or columns -i.e. that  are all NaN or 0 (count,sum) are removed.

        Parameters
        ----------
        data : DataFrame
            The DataFrame to operate on.
        values : column, optional
            Column to aggregate, optional.
        index : column, Grouper, array, or list of the previous
            If an array is passed, it must be the same length as the data. The
            list can contain any of the other types (except list). Keys to
            group by on the pivot table index. If an array is passed, it is
            being used as the same manner as column values.
        columns : column, Grouper, array, or list of the previous
            If an array is passed, it must be the same length as the data. The
            list can contain any of the other types (except list). Keys to
            group by on the pivot table column. If an array is passed, it is
            being used as the same manner as column values.
        aggfunc : str | list[str], default 'mean'
            If list of strings passed, the resulting pivot table will have
            hierarchical columns whose top level are the function names
            (inferred from the function objects themselves).
        fill_value : scalar, default None
            Value to replace missing values with (in the resulting pivot table,
            after aggregation).
        margins : bool, default False
            Add all row / columns (e.g. for subtotal / grand totals).
        dropna : bool, default True
            Do not include columns whose entries are all NaN.
        margins_name : str, default 'All'
            Name of the row / column that will contain the totals when margins
            is True.
        observed : bool, default False
            This only applies if any of the groupers are Categoricals. If True:
            only show observed values for categorical groupers. If False: show
            all values for categorical groupers.
        sort : bool, default True
            Specifies if the result should be sorted.
        **kwargs : dict|None default =None
            Optional keyword arguments to pass to aggfunc.

        Returns
        -------
        DataFrame
            Cross tabulation of the data.
        """
        _ = dropna

        logger.debug("pivot_table()")
        command: str = utils.get_command("pivot_table()", stack())

        if values is None:
            raise ValueError(
                "You must  specify at least one values column "
                "to report statistics about."
            )

        if isinstance(values, list) and len(values) > 1:
            raise ValueError(
                "Specifying multiple values columns is not currently supported."
            )

        # logger.debug(f"index is a {type(index)}:\n{index}")
        if not isinstance(index, list):
            index = [index]
        if columns is None:
            columns = []
        elif not isinstance(columns, list):
            columns = [columns]

        recompute_margins = margins and self._mitigation == "round"
        pandas_margins = False if recompute_margins else margins

        thiskwargs = {
            "values": values,
            "index": index,
            "columns": columns,
            "aggfunc": aggfunc,
            "fill_value": fill_value,
            "margins": pandas_margins,
            "dropna": False,
            "margins_name": margins_name,
            "observed": observed,
            "sort": sort,
        }

        if aggfunc == "mode":
            aggfunc = "agg_mode"
            thiskwargs["aggfunc"] = agg_mode

        thiskwargs.update(kwargs)

        series_index, series_columns = [], []
        for name in index:
            series_index.append(data[name])
        if len(columns) > 0:
            for name in columns:
                series_columns.append(data[name])

        values_series = data[values[0]] if isinstance(values, list) else data[values]

        model_details = TableModelDetails(
            index=series_index,
            columns=series_columns,
            values=values_series,
            thekwargs=thiskwargs,
            risk_appetite=self.sdc_checks.risk_appetite,
            command="pivot_table",
        )

        # Step 1: make the requested output
        table: DataFrame = pd.pivot_table(data, **thiskwargs)

        return self._process_table_output(
            method="pivot_table",
            command=command,
            table=table,
            model_details=model_details,
            aggfunc=aggfunc,
            margins=margins,
            margins_name=margins_name,
            get_redacted_func=get_redacted_pivottable,
        )

    def surv_func(
        self,
        time: Any,
        status: Any,
        output: str,
        entry: Any = None,
        title: Any = None,
        freq_weights: Any = None,
        exog: Any = None,
        bw_factor: float = 1.0,
        filename: str = "kaplan-meier.png",
    ) -> DataFrame | tuple[Any, str] | None:
        """Estimate the survival function.

        Parameters
        ----------
        time : array_like
            An array of times (censoring times or event times)
        status : array_like
            Status at the event time, status==1 is the ‘event’
            (e.g. death, failure), meaning the event occurs at the
            given value in time; status==0 indicates that censoring
            has occurred, meaning that the event occurs after the given value in time.
        output : str
            A string determine the type of output. Available options are ‘table’, ‘plot’.
        entry : array_like, optional An array of entry times for handling
            left truncation (the subject is not in the risk set on or before the entry time)
        title : str
            Optional title used for plots and summary output.
        freq_weights : array_like
            Optional frequency weights
        exog : array_like
            Optional, if present used to account for violation of independent censoring.
        bw_factor : float
            Band-width multiplier for kernel-based estimation. Only used if exog is provided.
        filename : str
            The name of the file where the plot will be saved. Only used if the output
            is a plot.

        Returns
        -------
        DataFrame
            The survival table.
        """
        logger.debug("surv_func()")
        command: str = utils.get_command("surv_func()", stack())

        survival_func: Any = sm.SurvfuncRight(
            time,
            status,
            entry,
            title,
            freq_weights,
            exog,
            bw_factor,
        )
        survival_table: pd.DataFrame = survival_func.summary()

        model_details = TableModelDetails(
            index=[survival_table["num at risk"]],
            risk_appetite=self.sdc_checks.risk_appetite,
            command="surv_func",
        )
        model_details.model_type = "survival"
        uniq_op = getattr(time, "unique", None)
        num_unique = len(time.unique()) if callable(uniq_op) else len(set(time))
        model_details.df_resid = len(status) - num_unique

        analysis = "KaplanMeier"
        evidence: SDCEvidence = self.sdc_checks.get_evidence_forall_analyses(
            [analysis], model_details
        )

        if self.federated:
            uid = f"output_{self.results.output_id}"
            self._store_federated_evidence(uid, command, [analysis], evidence)
            self.results.output_id += 1
            if output == "table":
                return survival_table
            if output == "plot":
                if utils.is_blocked_extension(
                    filename, self.results.blocked_extensions
                ):
                    return None
                unique_filename = ""
                unique_filename1 = utils.get_unique_artefact_filename(filename)
                if unique_filename1 is not None:
                    unique_filename = unique_filename1
                    survival_func.plot()  # pragma: no cover
                    plt.savefig(unique_filename)
                return (None, unique_filename)
            return None

        collatedres = ManyChecksResults()
        collatedres.allchecksresults[analysis] = (
            self.sdc_checks.run_checks_for_analysis(analysis, evidence, model_details)
        )

        fair_dict = collatedres.get_overall_fair()
        fair_dict.update(model_details.get_variable_type_dict())

        if self.suppress:
            survival_table = _rounded_survival_table(survival_table)

        if output == "table":
            # record output
            self.results.add(
                status=collatedres.get_overall_status(),
                output_type="table",
                properties={"method": "surv func"},
                sdc=collatedres.get_table_sdc(),
                fair=fair_dict,
                command=command,
                summary=collatedres.get_overall_summary(),
                outcome=pd.DataFrame(),
                output=[survival_table],
                comments=[],
            )
            if self.suppress:
                justadded = f"output_{self.results.output_id - 1}"
                self.results.add_exception(
                    justadded, "Events Reported when min_threshold accumulated"
                )
                self.results.results[justadded].status = "review"

            return survival_table

        if output == "plot":
            if utils.is_blocked_extension(filename, self.results.blocked_extensions):
                return None
            if self.suppress:
                plot = survival_table.plot(y="rounded_survival_fun", xlim=0, ylim=0)
            else:  # pragma: no cover
                plot = survival_func.plot()

            unique_filename = ""
            unique_filename1 = utils.get_unique_artefact_filename(filename)
            if unique_filename1 is not None:
                unique_filename = unique_filename1
                plt.savefig(unique_filename)

            self.results.add(
                status=collatedres.get_overall_status(),
                output_type="survival plot",
                properties={"method": "surv_func"},
                sdc=collatedres.get_table_sdc(),
                command=command,
                summary=collatedres.get_overall_summary(),
                outcome=pd.DataFrame(),
                output=[os.path.normpath(unique_filename)],
            )
            return (plot, unique_filename)
        return None

    def hist(
        self,
        data: DataFrame,
        column: str,
        by_val: Any = None,
        grid: bool = True,
        xlabelsize: int | None = None,
        xrot: float | None = None,
        ylabelsize: int | None = None,
        yrot: float | None = None,
        axis: Any = None,
        sharex: bool = False,
        sharey: bool = False,
        figsize: tuple[float, float] | None = None,
        layout: tuple[int, int] | None = None,
        bins: int | Any = 10,
        backend: str | None = None,
        legend: bool = False,
        filename: str = "histogram.png",
        **kwargs: Any,
    ) -> str | None:
        """Create a histogram from a single column.

        The dataset and the column's name should be passed to the function as parameters.
        If more than one column is used the histogram will not be calculated.

        To save the histogram plot to a file, the user can specify a filename otherwise
        'histogram.png' will be used as the filename. A number will be appended automatically
        to the filename to avoid overwriting the files.

        Parameters
        ----------
        data : DataFrame
            The pandas object holding the data.
        column : str
            The column that will be used to plot the histogram.
        by_val : object, optional
            If passed, then used to form histograms for separate groups.
        grid : bool, default True
            Whether to show axis grid lines.
        xlabelsize : int, default None
            If specified changes the x-axis label size.
        xrot : float, default None
            Rotation of x axis labels. For example, a value of 90 displays
            the x labels rotated 90 degrees clockwise.
        ylabelsize : int, default None
            If specified changes the y-axis label size.
        yrot : float, default None
            Rotation of y axis labels. For example, a value of 90 displays
            the y labels rotated 90 degrees clockwise.
        axis : Matplotlib axes object, default None
            The axes to plot the histogram on.
        sharex : bool, default True if ax is None else False
            In case subplots=True, share x axis and set some x axis labels to invisible;
            defaults to True if ax is None otherwise False if an ax is passed in.
            Note that passing in both an ax and sharex=True will alter all x axis
            labels for all subplots in a figure.
        sharey : bool, default False
            In case subplots=True, share y axis and set some y axis labels to invisible.
        figsize : tuple, optional
            The size in inches of the figure to create.
            Uses the value in matplotlib.rcParams by default.
        layout : tuple, optional
            Tuple of (rows, columns) for the layout of the histograms.
        bins : int or sequence, default 10
            Number of histogram bins to be used. If an integer is given, bins + 1 bin edges are
            calculated and returned. If bins is a sequence, gives bin edges,
            including left edge of first bin and right edge of last bin.
        backend : str, default None
            Backend to use instead of the backend specified in the option plotting.backend.
            For instance, ‘matplotlib’. Alternatively, to specify the plotting.backend for the
            whole session, set pd.options.plotting.backend.
        legend : bool, default False
            Whether to show the legend.
        filename:
            The name of the file where the plot will be saved.

        Returns
        -------
        matplotlib.Axes
            The histogram.
        str
            The name of the file where the histogram is saved.

        Notes
        -----
        When ``zeros_are_disclosive`` is set to ``False`` in the config, empty
        bins (count == 0) are excluded from the disclosure threshold check.
        This avoids flagging histograms as disclosive solely because outliers
        in a wide-spread column produced empty tail bins.
        """
        logger.debug("hist()")

        if utils.is_blocked_extension(filename, self.results.blocked_extensions):
            return None
        command: str = utils.get_command("hist()", stack())

        if isinstance(column, list):
            logger.info(
                "Calculating histogram for more than one columns is "
                "not currently supported. Please do each column separately."
            )
            return None

        col_series = data[column].dropna()
        if col_series.empty:
            logger.warning(
                "Column %s is empty after dropping NaN. \nEmpty Histogram not produced.",
                column,
            )
            self.results.add(
                status="fail",
                output_type="histogram",
                properties={"method": "histogram"},
                sdc={},
                fair={},
                command=command,
                summary="fail; empty column after dropping NaN",
                outcome=pd.DataFrame(),
                output=[],
            )
            return None

        analysis = "Histogram"
        model_details = TableModelDetails(
            index=[data[column]],
            thekwargs={"bins": bins},
            risk_appetite=self.sdc_checks.risk_appetite,
            command="hist",
        )

        is_federated, collatedres = self._process_analysis_output(
            command, [analysis], model_details
        )

        if is_federated:
            return None

        sdc_details: dict = collatedres.get_table_sdc()
        status = collatedres.get_overall_status()
        fair_dict = collatedres.get_overall_fair()
        fair_dict.update(model_details.get_variable_type_dict())
        summary = collatedres.get_overall_summary()
        unique_filename = ""
        unique_filename1 = utils.get_unique_artefact_filename(filename)
        if unique_filename1 is not None:
            unique_filename = unique_filename1
        output = []

        if status == "fail" and self.suppress:
            logger.warning(
                "Histogram will not be shown as the %s column is disclosive.",
                column,
            )
            summary = summary + "Disclosive Histogram Redacted."
            data["dummy"] = 1.0
            column = "dummy"

        else:
            summary += "Please also check bin ends and empty bins are not disclosive."
        data.hist(
            column=column,
            by=by_val,
            grid=grid,
            xlabelsize=xlabelsize,
            xrot=xrot,
            ylabelsize=ylabelsize,
            yrot=yrot,
            ax=axis,
            sharex=sharex,
            sharey=sharey,
            figsize=figsize,
            layout=layout,
            bins=bins,
            backend=backend,
            legend=legend,
            **kwargs,
        )

        plt.savefig(unique_filename)
        output = [os.path.normpath(unique_filename)]

        # record output
        self.results.add(
            status=status,
            output_type="histogram",
            properties={"method": "histogram"},
            sdc=sdc_details,
            fair=fair_dict,
            command=command,
            summary=summary,
            outcome=pd.DataFrame(),
            output=output,
        )
        return unique_filename

    def pie(
        self,
        data: pd.DataFrame,
        column: str,
        filename: str = "pie.png",
        **kwargs: Any,
    ) -> str | None:
        """Create a pie chart from a categorical column.

        Per-category counts are computed using value_counts(). If any
        category has fewer observations than THRESHOLD, the output is
        marked as "fail" and the chart is suppressed when
        suppress=True. Otherwise the chart is produced and marked as
        "review".

        The chart is saved to the artifacts directory with a unique incrementing
        number appended to avoid overwriting existing files.

        Parameters
        ----------
        data : DataFrame
            The pandas DataFrame holding the data.
        column : str
            The column whose category proportions will be plotted.
        filename : str, default 'pie.png'
            The name of the file where the chart will be saved.
        **kwargs
            Additional keyword arguments forwarded to
            matplotlib.axes.Axes.pie().

        Returns
        -------
        str
            The path to the saved pie chart file.
        """
        logger.debug("pie()")
        if utils.is_blocked_extension(filename, self.results.blocked_extensions):
            return None
        command: str = utils.get_command("pie()", stack())
        analysis = "PieChart"
        model_details = TableModelDetails(
            index=[data[column]],
            columns=[],
            thekwargs=dict(kwargs),
            risk_appetite=self.sdc_checks.risk_appetite,
            command="pie",
        )

        is_federated, collatedres = self._process_analysis_output(
            command, [analysis], model_details
        )

        if is_federated:
            return None

        sdc_details: dict = collatedres.get_table_sdc()
        overall_status: str = collatedres.get_overall_status()
        fair_dict = collatedres.get_overall_fair()
        fair_dict.update(model_details.get_variable_type_dict())
        summary = collatedres.get_overall_summary()
        # logger.debug("collaredres=%s", collatedres)

        output: list = []
        unique_filename = ""
        unique_filename1 = utils.get_unique_artefact_filename(filename)
        if unique_filename1 is not None:
            unique_filename = unique_filename1
        # gget counts to display
        counts = data[column].value_counts()
        # redact if needed
        if self.suppress and "MinimumThresholdCheck" in summary:
            logger.warning(
                "Pie chart will not be shown as the %s column is disclosive.",
                column,
            )
            overall_status = "fail"
            summary = summary + " Pie Chart Redacted."
            counts[:] = 0.01
        else:
            summary += "Please also check for missing categories."
        _, ax = plt.subplots()
        ax.pie(counts.values, labels=counts.index, **kwargs)
        plt.savefig(unique_filename)
        output = [os.path.normpath(unique_filename)]

        self.results.add(
            status=overall_status,
            output_type="pie chart",
            properties={"method": "pie"},
            sdc=sdc_details,
            fair=fair_dict,
            command=command,
            summary=summary,
            outcome=pd.DataFrame(),
            output=output,
            comments=[],
        )

        return unique_filename

    def lineplot(
        self,
        data: pd.DataFrame,
        x: str | None = None,
        y: str | None = None,
        hue: str | None = None,
        filename: str = "line.png",
        **kwargs: Any,
    ) -> str | None:
        """Create a line chart from two columns using seaborn lineplot.

        The underlying data points are evaluated for disclosure control. If
        the underlying data triggers disclosure failures, the chart is
        suppressed when suppress=True. Otherwise the chart is produced and
        marked as "review" or "safe".

        The chart is saved to the artifacts directory with a unique incrementing
        number appended to avoid overwriting existing files.

        Parameters
        ----------
        data : DataFrame
            The pandas DataFrame holding the data.
        x : str, default None
            The column for the x-axis.
        y : str, default None
            The column for the y-axis.
        hue : str, default None
            Grouping variable that will produce lines with different colors. Can be either categorical or numeric, although color mapping will behave differently in latter case.
        filename : str, default 'line.png'
            The name of the file where the chart will be saved.
        **kwargs
            Additional keyword arguments forwarded to matplotlib.axes.Axes.plot().

        Returns
        -------
        str
            The path to the saved line chart file.
        """
        logger.debug("line()")
        if utils.is_blocked_extension(filename, self.results.blocked_extensions):
            return None

        # Checking if the data is pre-aggregated or there is only one observation per entity
        if isinstance(data, pd.DataFrame) and not data.empty and len(data.columns) > 0:
            first_col_counts = data.iloc[:, 0].value_counts(dropna=True)
            if not first_col_counts.empty and (first_col_counts <= 1).all():
                logger.warning(
                    "Each observation appears to represent a single row, which may indicate pre-aggregated or potentially disclosive data. "
                    "If applicable, provide raw, unaggregated data in long format to support full statistical disclosure checks."
                )
                return None

        command: str = utils.get_command("line()", stack())
        analysis = "LineGraph"

        model_details = TableModelDetails(
            index=[data[x]] if x is not None else None,
            columns=[data[hue]] if hue is not None else None,
            thekwargs=dict(kwargs),
            risk_appetite=self.sdc_checks.risk_appetite,
            command="line",
        )

        is_federated, collatedres = self._process_analysis_output(
            command, [analysis], model_details
        )

        if is_federated:
            return None

        sdc_details: dict = collatedres.get_table_sdc()
        overall_status: str = collatedres.get_overall_status()
        fair_dict = collatedres.get_overall_fair()
        fair_dict.update(model_details.get_variable_type_dict())
        summary = collatedres.get_overall_summary()

        output: list = []
        unique_filename = ""
        unique_filename1 = utils.get_unique_artefact_filename(filename)
        if unique_filename1 is not None:
            unique_filename = unique_filename1

        # redcat if needed
        if self.suppress and "MinimumThresholdCheck" in summary:
            data, suppressed_points = _mask_unsafe_line_points(
                data=data,
                x=x,
                y=y,
                hue=hue,
                threshold=self.sdc_checks.risk_appetite["safe_dof_threshold"],
            )
            if suppressed_points:
                logger.warning(
                    f"Line chart points below threshold were redacted: {suppressed_points}"
                )
                overall_status = "fail"
                summary += " Line chart partially redacted."
        else:
            summary += " Line chart generated successfully."

        # Call the seaborn lineplot()
        sns.lineplot(data=data, x=x, y=y, hue=hue, **kwargs)
        plt.savefig(unique_filename)
        output = [os.path.normpath(unique_filename)]

        self.results.add(
            status=overall_status,
            output_type="line chart",
            properties={"method": "line"},
            sdc=sdc_details,
            fair=fair_dict,
            command=command,
            summary=summary,
            outcome=pd.DataFrame(),
            output=output,
            comments=[],
        )

        return unique_filename


def _rounded_survival_table(
    survival_table: pd.DataFrame,
    num_at_risk_col: str = "num at risk",
    num_events_col: str = "num events",
) -> pd.DataFrame:
    """Calculate the rounded survival function.

    Internal helper function for survival analysis with disclosure control.
    Applies rounding to survival tables to prevent disclosure of small counts.

    Parameters
    ----------
    survival_table : pd.DataFrame
        The survival table containing survival analysis results.
    num_at_risk_col : str, default "num at risk"
        Name of the column containing number at risk values.
    num_events_col : str, default "num events"
        Name of the column containing number of events.

    Returns
    -------
    pd.DataFrame
        The survival table with rounded survival function added.
    """
    death_censored = (
        survival_table[num_at_risk_col].shift(periods=1)
        - survival_table[num_at_risk_col]
    )
    death_censored = death_censored.tolist()
    survivor = survival_table[num_at_risk_col].tolist()
    deaths = survival_table[num_events_col].tolist()
    rounded_num_of_deaths = []
    rounded_num_at_risk = []
    sub_total = 0
    total_death = 0

    for i, data in enumerate(survivor):
        if i == 0:
            rounded_num_at_risk.append(data)
            rounded_num_of_deaths.append(deaths[i])
            continue
        sub_total += death_censored[i]
        total_death += deaths[i]
        if sub_total < SURVIVAL_THRESHOLD:
            rounded_num_at_risk.append(rounded_num_at_risk[i - 1])
            rounded_num_of_deaths.append(0)
        else:
            rounded_num_at_risk.append(data)
            rounded_num_of_deaths.append(total_death)
            total_death = 0
            sub_total = 0

    rounded_survival_func = []
    for i, data in enumerate(rounded_num_of_deaths):
        if i == 0:
            rounded_survival_func.append(survival_table["Surv prob"].iloc[i])
            continue
        rounded_survival_func.insert(
            i,
            ((rounded_num_at_risk[i] - data) / rounded_num_at_risk[i])
            * rounded_survival_func[i - 1],
        )
    survival_table["rounded_survival_fun"] = rounded_survival_func
    return survival_table


def _mask_unsafe_line_points(
    data: pd.DataFrame,
    x: str | None,
    y: str | None,
    hue: str | None,
    threshold: int,
) -> tuple[pd.DataFrame, list[tuple]]:
    """Mask the disclosive line chart points.

    Parameters
    ----------
    data : pd.DataFrame
        The pandas DataFrame holding the data.
    x : str
        The column for the x-axis.
    y : str
        The column for the y-axis.
    hue : str | None
        Grouping variable that will produce lines with different colors. Can be either categorical or numeric, although color mapping will behave differently in latter case.
    threshold : int
        Minimum threshold check.

    Returns
    -------
    tuple[pd.DataFrame, list[tuple]]
        (redacted_data, unsafe_keys) where redacted_data is a copy of the data with the y set to np.nan for the disclosive group
        and the unsafe_keys is a list of the disclosive groups.
    """
    redacted_data = data.copy()
    group_cols = [x] if hue is None else [x, hue]

    # Count the y observations per plotted group
    counts = (
        data.groupby(group_cols, observed=False, dropna=False)[y]
        .count()
        .reset_index(name="n_obs")
    )

    unsafe_df = counts.loc[counts["n_obs"] < threshold, group_cols]

    if hue is None:
        mask = redacted_data[x].isin(unsafe_df[x])
    else:
        unsafe_index = pd.MultiIndex.from_frame(unsafe_df)
        row_index = pd.MultiIndex.from_frame(redacted_data[group_cols])
        mask = row_index.isin(unsafe_index)

    unsafe_keys: list[tuple] = sorted(
        {tuple(row) for row in unsafe_df.itertuples(index=False, name=None)},
        key=str,
    )

    redacted_data.loc[mask, y] = np.nan
    return redacted_data, unsafe_keys
