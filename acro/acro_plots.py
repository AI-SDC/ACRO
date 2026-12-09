"""ACRO: Plots functions."""

from __future__ import annotations

import logging
import os
from inspect import stack
from typing import Any

import numpy as np
import pandas as pd
import seaborn as sns
from matplotlib import pyplot as plt
from pandas import DataFrame

from . import utils
from .record import Records
from .sdcchecks import ChecksResults, ManyChecksResults, SDCChecks, SDCEvidence
from .table_utils import AGGFUNC_TO_TYPE, collate_risk_assessments, get_redacted_line_plot, build_federated_evidence
from .tablemodeldetails import TableModelDetails
from .utils import ALLOWED_MITIGATIONS

logger = logging.getLogger("acro")


class Plots:
    """Create plots."""

    
    def __init__(
        self,
        suppress: bool = False,
        mitigation: str | None = None,
    ) -> None:
        """Initialise a Tables instance with the chosen mitigation strategy."""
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

    def _process_plot_output(
        self,
        command,
        model_details: TableModelDetails,
        estimator: str | None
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

        analysis_names: list[str] = self.aggfunc_to_string(estimator)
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

    def aggfunc_to_string(self, estimator: Any) -> list[str]:
        """Turn estimator into SDC analysis name."""
        sdc_name = AGGFUNC_TO_TYPE.get(estimator)
        if sdc_name is None:
            supported_estimators = ", ".join(AGGFUNC_TO_TYPE.keys())
            logger.warning(
                "Unsupported estimator %r. Supported estimators are: %s",
                estimator,
                supported_estimators,
            )
            return []
        return [sdc_name]

    def lineplot(
        self,
        data: pd.DataFrame,
        x: str | None = None,
        y: str | None = None,
        hue: str | None = None,
        estimator: str | None = "mean",
        filename: str = "line.png",
        get_redacted_func = get_redacted_line_plot,
        **kwargs: Any,
    ) -> str | None:
        """Create a line chart from columns in ``data`` using seaborn lineplot.

        The underlying data points are evaluated for disclosure control. When
        ``suppress`` is enabled, rows belonging to flagged points are removed
        before plotting.
        """
        logger.debug("lineplot()")
        if utils.is_blocked_extension(filename, self.results.blocked_extensions):
            return None

        command: str = utils.get_command("lineplot()", stack())

        # If the user ask to plot each point without aggregating -- fail
        if estimator is None:
            logger.warning(
                "ACRO lineplot does not support unaggregated points (estimator=None) due"
                " to SDC risk. Pass a supported estimator (e.g., 'mean') instead."
            )
            return None

        # Check if data appears pre-aggregated / one row per entity
        if isinstance(data, pd.DataFrame) and not data.empty and len(data.columns) > 0:
            first_col_counts = data.iloc[:, 0].value_counts(dropna=True)
            if not first_col_counts.empty and (first_col_counts <= 1).all():
                logger.warning(
                    "Each observation appears to represent a single row, which may indicate "
                    "pre-aggregated or potentially disclosive data. If applicable, provide "
                    "raw, unaggregated data in long format to support full SDC checks."
                )
                return None

        model_details = TableModelDetails(
            index=[data[x]] if x is not None else None,
            columns=[data[hue]] if hue is not None else None,
            values=data[y] if y is not None else None,
            thekwargs={"aggfunc": estimator},
            risk_appetite=self.sdc_checks.risk_appetite,
            command="line",
        )

        is_federated, collatedres = self._process_plot_output(
            command = command,
            model_details=model_details,
            estimator=estimator
        )

        if is_federated:
            return None

        # Organise the aggregated line plot points into a table
        point_grid = self._build_point_grid(
            data=data, x=x, y=y, hue=hue, estimator=estimator
        )

        collated_assessment = collate_risk_assessments(
            point_grid, collatedres.allchecksresults
        )

        fair_dict = collatedres.get_overall_fair()
        sdc_details: dict[str, Any] = collatedres.get_table_sdc()
        overall_status: str = collatedres.get_overall_status()
        summary: str = collatedres.get_overall_summary()
        
        plot_data = data
        if self.suppress and "MinimumThresholdCheck" in summary:
            plot_data = get_redacted_func(model_details, collated_assessment)
            overall_status = "review"
            summary = summary + " Line chart partially redacted."
        else:
            summary += " Line chart generated successfully."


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
        return unique_filename

    def _build_point_grid(
        self,
        data: DataFrame,
        x: str | None,
        y: str | None,
        hue: str | None,
        estimator: str | None,
    ) -> DataFrame:
        """Construct an aggregated grid matching the plotted points in a line plot."""
        index_arg = data[x] if x is not None else pd.Series(data.index, name="index")

        if hue is not None:
            cols_arg = data[hue]
        else:
            # add a constant column to do the crosstab
            default_col_name = (
                data[y].name if y is not None and data[y].name is not None else "all"
            )
            cols_arg = pd.Series(
                [default_col_name] * len(data), index=data.index, name=None
            )

        if y is not None:
            grid = pd.crosstab(
                index=index_arg,
                columns=cols_arg,
                values=data[y],
                aggfunc=estimator,
                dropna=False,
            )
        else:
            grid = pd.crosstab(index=index_arg, columns=cols_arg, dropna=False)

        if hue is None:
            grid.columns.name = None

        return grid