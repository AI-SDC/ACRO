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
    get_redacted_line_plot,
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
        get_redacted_func=get_redacted_line_plot,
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

        if not self._validate_lineplot_inputs(
            data=data,
            x=x,
            hue=hue,
            style=style,
            size=size,
            units=units,
            weights=weights,
            estimator=estimator,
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
            command="line",
        )

        is_federated, collatedres = self._process_plot_output(
            command=command, model_details=model_details, estimator=estimator
        )

        if is_federated:
            return None

        # Organise the aggregated line plot points into a table
        point_table = self._build_point_table(
            data=data, x=x, y=y, hue=hue, style=style, size=size, estimator=estimator
        )

        logger.info(
            "outcome_df contains the SDC check results for the requested line "
            "plot, shown as a table."
        )

        collated_assessment = collate_risk_assessments(
            point_table, collatedres.allchecksresults
        )

        fair_dict = collatedres.get_overall_fair()
        sdc_details: dict[str, Any] = collatedres.get_table_sdc()
        overall_status: str = collatedres.get_overall_status()
        summary: str = collatedres.get_overall_summary()

        plot_data = data
        if self.suppress and "fail" in overall_status:
            plot_data = get_redacted_func(model_details, collated_assessment)
            logger.info(
                "Please note: missing markers or gaps along the x-axis"
                " indicate that data points failing disclosure control checks were"
                " redacted. The suppressed line plot joins neighbouring non-redacted points."
            )
            summary = summary + " Line chart partially redacted."

        unique_filename = ""
        unique_filename1 = utils.get_unique_artefact_filename(filename)
        if unique_filename1 is not None:
            unique_filename = unique_filename1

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
        fig.savefig(unique_filename)
        plt.close(fig)

        output = [os.path.normpath(unique_filename)] if unique_filename else []

        self.results.add(
            status=overall_status,
            output_type="line plot",
            properties={"method": "lineplot"},
            sdc=sdc_details,
            fair=fair_dict,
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

    def _validate_lineplot_inputs(
        self,
        data: pd.DataFrame,
        x: str | None,
        hue: str | None,
        style: str | None,
        size: str | None,
        units: str | None,
        weights: str | None,
        estimator: str | None,
    ) -> bool:
        """Return False and log a warning if inputs/parameters violate ACRO rules."""
        if estimator is None:
            logger.warning(
                "ACRO lineplot does not support unaggregated points (estimator=None) due"
                " to potentially disclosure risk. Please pass a supported estimator (e.g., 'mean') instead."
            )
            return False

        if units is not None:
            logger.warning(
                "ACRO lineplot does not support `units` because `units` is "
                "intended to plot a separate line per each unit (`estimator=None`), "
                "which poses a potential disclosure risk."
            )
            return False

        if weights is not None:
            logger.warning("ACRO lineplot does not currently support `weights`.")
            return False

        if isinstance(data, pd.DataFrame) and not data.empty:
            is_wide = x is None and len(data.columns) > 1
            has_single_row_groups = False
            grouping_cols = [col for col in (hue, style, size) if col is not None]
            if x is not None and x in data.columns:
                group_counts = data.groupby(
                    [x] + grouping_cols, dropna=False, observed=False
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
        """Create a table showing the plotted points in a line plot."""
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
