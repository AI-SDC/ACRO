"""ACRO: Plots functions."""

from __future__ import annotations

import logging
import os
from inspect import stack
from typing import Any

import pandas as pd
import seaborn as sns
from matplotlib import pyplot as plt
from pandas import DataFrame

from . import utils
from .record import Records
from .sdcchecks import ManyChecksResults, SDCChecks, SDCEvidence
from .table_utils import (
    aggfunc_to_strings,
    build_federated_evidence,
    collate_risk_assessments,
    get_redacted_plot,
)
from .tablemodeldetails import TableModelDetails
from .utils import ALLOWED_PLOT_MITIGATIONS

logger = logging.getLogger("acro")


class Plots:
    """Create plots."""

    def __init__(
        self,
        suppress: bool = False,
        mitigation: str | None = None,
    ) -> None:
        """Initialise a Plot instance with the chosen mitigation strategy."""
        self._mitigation: str = "none"
        if mitigation is None:
            mitigation = "suppress" if suppress else "none"
        self.mitigation = mitigation
        self.results: Records = Records()
        self.sdc_checks = SDCChecks({})
        self.federated: bool = False
        self._federated_evidence: dict = {}

    @property
    def mitigation(self) -> str:
        """Return the current mitigation strategy."""
        return self._mitigation

    @mitigation.setter
    def mitigation(self, value: str) -> None:
        if value == "round":
            logger.info(
                "At the moment, the only mitigation available for plots is "
                "'suppress'. Please enable suppression using "
                "acro.enable_suppression(). For now I am proceeding with no "
                "mitigation."
            )
            self._mitigation = "none"
            return
        if value not in ALLOWED_PLOT_MITIGATIONS:
            logger.info(
                "Sorry, I don't recognise the mitigation %r. "
                "It should be one of %s. You can turn on suppression later using "
                "acro.enable_suppression(). For now I am proceeding with no "
                "mitigation.",
                value,
                sorted(ALLOWED_PLOT_MITIGATIONS),
            )
            self._mitigation = "none"
            return
        self._mitigation = value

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

    def _process_plot_output(
        self, command, model_details: TableModelDetails, estimator: str | None
    ) -> tuple[bool, ManyChecksResults]:
        """Process line plot output in federated or standalone mode.

        Handles SDC checks, mitigation, and output recording.

        Parameters
        ----------
        command : str
            The command string captured from the call stack.
        model_details : TableModelDetails
            The model details.
        estimator : str | list[str] | None
            Method for aggregating across multiple observations of the y variable at the same x level. If None, all observations will be drawn.

        Returns
        -------
        ManyChecksResults
            The processed table (possibly modified by mitigation).
        """
        analysis_names: list[str] = aggfunc_to_strings(estimator)
        evidence: SDCEvidence = self.sdc_checks.get_evidence_forall_analyses(
            analysis_names, model_details
        )

        if self.federated:
            uid = f"output_{self.results.output_id}"
            self._federated_evidence[uid] = build_federated_evidence(
                command=command,
                analysis_names=analysis_names,
                evidence=evidence,
            )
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

    def _record_plot_result(
        self,
        fig: plt.Figure,
        filename: str,
        output_type: str,
        method: str,
        command: str,
        summary: str,
        collatedres: Any,
    ) -> str:
        unique_filename = utils.get_unique_artefact_filename(filename) or ""
        if unique_filename:
            fig.savefig(unique_filename)
        plt.close(fig)

        overall_status: str = collatedres.get_overall_status()
        output = [os.path.normpath(unique_filename)] if unique_filename else []

        self.results.add(
            status=overall_status,
            output_type=output_type,
            properties={"method": method},
            sdc=collatedres.get_table_sdc(),
            fair=collatedres.get_overall_fair(),
            command=command,
            summary=summary,
            outcome=pd.DataFrame(),
            output=output,
            comments=[],
        )

        if self._mitigation == "suppress" and overall_status == "fail":
            just_added = f"output_{self.results.output_id - 1}"
            self.results.add_exception(
                just_added, "Suppression automatically applied where needed"
            )
            self.results.results[just_added].status = "review"
            logger.info("Status changed to review after applying suppression")

        return unique_filename

    def lineplot(
        self,
        data: pd.DataFrame,
        x: str | None = None,
        y: str | None = None,
        hue: str | None = None,
        size: str | None = None,
        style: str | None = None,
        units: str | None = None,
        weights: str | None = None,
        estimator: str | None = "mean",
        filename: str = "line.png",
        get_redacted_func=get_redacted_plot,
        **kwargs: Any,
    ) -> str | None:
        """Create a line chart from columns in ``data`` using seaborn lineplot.

        The underlying data points are evaluated for disclosure control. When
        ``suppress`` is enabled, rows belonging to flagged points are removed
        before plotting.

        Parameters
        ----------
        data : DataFrame
            The pandas DataFrame holding the data.
        x : str | None
            The column for the x-axis.
        y : str | None
            The column for the y-axis.
        hue : str | None
            Grouping variable that will produce lines with different colors. Can be either categorical or numeric, although color mapping will behave differently in latter case.
        size : str | None
            Grouping variable that will produce lines with different widths. Can be either categorical or numeric, although size mapping will behave differently in latter case.
        style : str | None
            Grouping variable that will produce lines with different dashes and/or markers. Can have a numeric dtype but will always be treated as categorical.
        units : str | None = None
            Grouping variable identifying sampling units. When used, a separate line will be drawn for each unit with appropriate semantics, but no legend entry will be added. Useful for showing distribution of experimental replicates when exact identities are not needed.
        weights : str | None = None
            Data values or column used to compute weighted estimation. Note that use of weights currently limits the choice of statistics to a ‘mean’ estimator and ‘ci’ errorbar.
        estimator:
            Method for aggregating across multiple observations of the y variable at the same x level. If None, all observations will be drawn.
        filename : str, default 'line.png'
            The name of the file where the chart will be saved.
        get_redacted_func : callable
            Function to redact the plot (get_redacted_plot)
        **kwargs
            Additional keyword arguments forwarded to matplotlib.axes.Axes.plot().

        Returns
        -------
        str
            The path to the saved line chart file.
        """
        logger.debug("lineplot()")
        if utils.is_blocked_extension(filename, self.results.blocked_extensions):
            return None

        command: str = utils.get_command("lineplot()", stack())

        if not self._validate_plot_parameters(
            data=data,
            x=x,
            hue=hue,
            style=style,
            size=size,
            units=units,
            weights=weights,
            estimator=estimator,
            plot_name="lineplot",
        ):
            return None

        # Define the columns depending on which the grouping variables included in the function call
        grouping_columns = [data[col] for col in (hue, style, size) if col is not None]

        model_details = TableModelDetails(
            index=[data[x]] if x is not None else None,
            columns=grouping_columns if grouping_columns else None,
            values=data[y] if y is not None else None,
            thekwargs={"aggfunc": estimator},
            risk_appetite=self.sdc_checks.risk_appetite,
            command="lineplot",
        )

        collatedres = self._run_sdc_evaluation(
            command=command, model_details=model_details, estimator=estimator
        )
        if collatedres is None:
            return None

        plot_data, summary_suffix = self._apply_plot_redaction(
            plot_data=data,
            model_details=model_details,
            collatedres=collatedres,
            estimator=estimator,
            point_table_kwargs={
                "x": x,
                "y": y,
                "hue": hue,
                "style": style,
                "size": size,
            },
            get_redacted_func=get_redacted_func,
            redaction_log_msg=(
                "Please note: missing markers or gaps along the x-axis"
                " indicate that data points failing disclosure control checks were"
                " redacted. The suppressed line plot joins neighbouring non-redacted points."
            ),
            redaction_suffix=" Line chart partially redacted.",
            plot_label="line",
        )

        summary = collatedres.get_overall_summary() + summary_suffix

        fig, ax = plt.subplots()
        sns.lineplot(
            data=plot_data,
            x=x,
            y=y,
            hue=hue,
            style=style,
            size=size,
            estimator=estimator,
            ax=ax,
            **kwargs,
        )

        return self._record_plot_result(
            fig=fig,
            filename=filename,
            output_type="line plot",
            method="lineplot",
            command=command,
            summary=summary,
            collatedres=collatedres,
        )

    def barplot(
        self,
        data: pd.DataFrame,
        x: str | None = None,
        y: str | None = None,
        hue: str | None = None,
        units: str | None = None,
        weights: str | None = None,
        orient: str | None = None,
        estimator: str | None = "mean",
        filename: str = "bar.png",
        get_redacted_func=get_redacted_plot,
        **kwargs: Any,
    ) -> str | None:
        """Create a bar plot from columns in ``data`` using seaborn barplot.

        The underlying data points are evaluated for disclosure control. When
        ``suppress`` is enabled, rows belonging to flagged points are removed
        before plotting.

        Parameters
        ----------
        data : DataFrame
            The pandas DataFrame holding the data.
        x : str | None
            The column for the x-axis.
        y : str | None
            The column for the y-axis.
        hue : str | None
            Grouping variable that will produce lines with different colors. Can be either categorical or numeric, although color mapping will behave differently in latter case.
        units : str | None
            Identifier of sampling units; used by the errorbar function to perform a multilevel bootstrap and account for repeated measures
        weights : str | None
            Data values or column used to compute weighted statistics. Note that the use of weights may limit other statistical options.
        orient : str | None = None
            Orientation of the plot (vertical or horizontal). This is usually inferred based on the type of the input variables, but it can be used to resolve ambiguity when both x and y are numeric or when plotting wide-form data.
        estimator : str | None = "mean
            Statistical function to estimate within each categorical bin.
        filename : str, default 'line.png'
            The name of the file where the chart will be saved.
        get_redacted_func : callable
            Function to redact the plot (get_redacted_plot)
        **kwargs
            Additional keyword arguments forwarded to matplotlib.axes.Axes.plot().

        Returns
        -------
        str
            The path to the saved bar chart file.
        """
        logger.debug("barplot()")
        if utils.is_blocked_extension(filename, self.results.blocked_extensions):
            return None

        command: str = utils.get_command("barplot()", stack())

        if not self._validate_plot_parameters(
            data=data,
            x=x,
            y=y,
            hue=hue,
            units=units,
            weights=weights,
            estimator=estimator,
            orient=orient,
            plot_name="barplot",
        ):
            return None

        is_horizontal = self._is_horizontal_barplot(data=data, x=x, y=y, orient=orient)

        # Select categorical and value columns for the bar plot based on orientation.
        if x is not None and y is not None:
            cat_col = y if is_horizontal else x
            val_col = x if is_horizontal else y
            plot_data = data
        # When only one axis is provided, treat a numeric column as the value column;
        # otherwise log a warning and require a numeric column.
        else:
            only_col = x if x is not None else y
            if (
                only_col is None
                or only_col not in data.columns
                or not pd.api.types.is_numeric_dtype(data[only_col])
            ):
                logger.warning(
                    "ACRO barplot with a single axis requires a numeric column; "
                    "Please, cast to the appropriate data type before plotting or use a numeric column."
                )
                return None

            # Creat a dummy index to pass to the TableModelDetails
            plot_data = data.copy()
            plot_data["dummy_index"] = "all"
            cat_col = "dummy_index"
            val_col = only_col

        model_details = TableModelDetails(
            index=[plot_data[cat_col]],
            columns=[plot_data[hue]] if hue is not None else None,
            values=plot_data[val_col],
            thekwargs={"aggfunc": estimator},
            risk_appetite=self.sdc_checks.risk_appetite,
            command="barplot",
        )

        collatedres = self._run_sdc_evaluation(
            command=command, model_details=model_details, estimator=estimator
        )
        if collatedres is None:
            return None

        plot_data, summary_suffix = self._apply_plot_redaction(
            plot_data=plot_data,
            model_details=model_details,
            collatedres=collatedres,
            estimator=estimator,
            point_table_kwargs={"x": cat_col, "y": val_col, "hue": hue},
            get_redacted_func=get_redacted_func,
            redaction_log_msg=(
                "Please note: gaps along the x-axis indicate that "
                "data points failing disclosure control checks were redacted."
            ),
            redaction_suffix=" Bar chart partially redacted.",
            plot_label="bar",
        )

        summary = collatedres.get_overall_summary() + summary_suffix

        fig, ax = plt.subplots()
        sns.barplot(
            data=plot_data,
            x=x,
            y=y,
            hue=hue,
            estimator=estimator,
            orient=orient,
            ax=ax,
            **kwargs,
        )

        return self._record_plot_result(
            fig=fig,
            filename=filename,
            output_type="bar plot",
            method="barplot",
            command=command,
            collatedres=collatedres,
            summary=summary,
        )

    def _validate_plot_parameters(
        self,
        data: pd.DataFrame,
        plot_name: str,
        x: str | None,
        hue: str | None,
        units: str | None,
        weights: str | None,
        estimator: str | None,
        style: str | None = None,
        size: str | None = None,
        y: str | None = None,
        orient: str | None = None,
    ) -> bool:
        """Return False and log a warning if inputs/parameters are not currently supported."""
        if estimator is None:
            logger.warning(
                "ACRO %s does not support unaggregated points (estimator=None) due"
                " to potentially disclosure risk. Please pass a supported estimator (e.g., 'mean') instead.",
                plot_name,
            )
            return False

        if units is not None:
            logger.warning(
                "ACRO %s does not support `units` because `units` is "
                "intended to plot a separate line per each unit (`estimator=None`), "
                "which poses a potential disclosure risk.",
                plot_name,
            )
            return False

        if weights is not None:
            logger.warning("ACRO %s does not currently support `weights`.", plot_name)
            return False

        # Check if the data is a wide data or there is one row per obsevation
        if isinstance(data, pd.DataFrame) and not data.empty:
            if x is not None and y is not None:
                is_horizontal = (
                    self._is_horizontal_barplot(data=data, x=x, y=y, orient=orient)
                    if plot_name == "barplot"
                    else False
                )
                base_col: str | None = y if is_horizontal else x
            else:
                base_col = x if x is not None else y
            is_wide = x is None and y is None and len(data.columns) > 1
            has_single_row_groups = False
            grouping_cols = [col for col in (hue, style, size) if col is not None]
            is_single_axis_barplot = plot_name == "barplot" and (
                (x is None) != (y is None)
            )
            if (
                not is_single_axis_barplot
                and base_col is not None
                and base_col in data.columns
            ):
                group_cols = [base_col] + grouping_cols
                group_counts = data.groupby(
                    group_cols, dropna=False, observed=False
                ).size()
                has_single_row_groups = (
                    not group_counts.empty and (group_counts <= 1).all()
                )

            if is_wide or has_single_row_groups:
                logger.warning(
                    "Each observation appears to represent a single row, which may"
                    " indicate pre-aggregated or potentially disclosive data. If"
                    " applicable, provide raw, unaggregated data in long format to"
                    " support full SDC checks."
                )
                return False

        return True

    def _run_sdc_evaluation(
        self,
        command: str,
        model_details: TableModelDetails,
        estimator: str | None,
    ) -> Any | None:
        is_federated, collatedres = self._process_plot_output(
            command=command,
            model_details=model_details,
            estimator=estimator,
        )
        if is_federated:
            return None
        return collatedres

    def _build_point_table(
        self,
        data: DataFrame,
        x: str | None,
        y: str | None,
        hue: str | None,
        estimator: str | None,
        style: str | None = None,
        size: str | None = None,
    ) -> DataFrame:
        """Create a table showing the plotted points in a plot."""
        index_arg = data[x] if x is not None else pd.Series(data.index, name="index")

        group_cols = [col for col in (hue, style, size) if col is not None]
        if len(group_cols) == 1:
            cols_arg = data[group_cols[0]]
        elif len(group_cols) > 1:
            cols_arg = [data[col] for col in group_cols]
        else:
            default_col_name = (
                data[y].name if y is not None and data[y].name is not None else "all"
            )
            cols_arg = pd.Series(
                [default_col_name] * len(data), index=data.index, name=None
            )

        table = pd.crosstab(
            index=index_arg,
            columns=cols_arg,
            values=data[y],
            aggfunc=estimator,
            dropna=False,
        )

        if not group_cols:
            table.columns.name = None

        return table

    def _apply_plot_redaction(
        self,
        plot_data: pd.DataFrame,
        model_details: TableModelDetails,
        collatedres: Any,
        estimator: str | None,
        point_table_kwargs: dict[str, Any],
        get_redacted_func: Any,
        redaction_log_msg: str,
        redaction_suffix: str,
        plot_label: str,
    ) -> tuple[pd.DataFrame, str]:
        point_table = self._build_point_table(
            data=plot_data,
            estimator=estimator,
            **point_table_kwargs,
        )
        logger.info(
            f"outcome_df contains the SDC check results for the requested {plot_label} "
            "plot, shown as a table."
        )
        collated_assessment = collate_risk_assessments(
            point_table, collatedres.allchecksresults
        )

        overall_status: str = collatedres.get_overall_status()
        summary_suffix = ""
        if self.suppress and "fail" in overall_status and callable(get_redacted_func):
            plot_data = get_redacted_func(model_details, collated_assessment)
            logger.info(redaction_log_msg)
            summary_suffix = redaction_suffix

        return plot_data, summary_suffix

    def _is_horizontal_barplot(
        self,
        data: pd.DataFrame,
        x: str | None,
        y: str | None,
        orient: str | None = None,
    ) -> bool:
        """Check if the barplot would be horizontal or vertical."""
        if orient in ("h", "y", "horizontal"):
            return True
        if orient in ("v", "x", "vertical"):
            return False

        if x is None and y is not None:
            return True
        if y is None and x is not None:
            return False

        # Define the orient based on the type of the columns. The numric column will be the grouping column
        if isinstance(data, pd.DataFrame) and x in data.columns and y in data.columns:
            x_is_num = pd.api.types.is_numeric_dtype(data[x])
            y_is_num = pd.api.types.is_numeric_dtype(data[y])
            if x_is_num and not y_is_num:
                return True
            if y_is_num and not x_is_num:
                return False

        return False
