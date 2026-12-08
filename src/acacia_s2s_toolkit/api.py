# SPDX-FileCopyrightText: 2026 European Centre for Medium-Range Weather Forecasts (ECMWF)
# SPDX-License-Identifier: Apache-2.0

"""
Short access to the toolkit's main functions, in the style of ``matplotlib.pyplot``::

    import acacia_s2s_toolkit.api as s2s

    skill = s2s.verify_probabilistic(product, obs)

The longer imports, e.g.
``from acacia_s2s_toolkit.verify_probabilistic import verify_probabilistic``, still work.
"""

# Added: one place that gathers the public functions, so users need a single import.
# It is a separate module (not __init__.py) so that function names do not hide the
# modules of the same name, and so that importing the package stays lightweight.
from acacia_s2s_toolkit.bias_correction import bias_correct
from acacia_s2s_toolkit.download_forecast import download_forecast
from acacia_s2s_toolkit.download_hindcast import download_hindcast
from acacia_s2s_toolkit.download_S2Stc_tracks import (
    download_forecast_TCtracks,
    download_reforecast_TCtracks,
)
from acacia_s2s_toolkit.postprocess import (
    aggregate,
    align_grid,
    align_obs_to_model_time,
    align_obs_to_product,
    fcst_to_effective_lead_time,
    hcst_to_effective_lead_time,
    read_netcdf,
    set_verbose,
)
from acacia_s2s_toolkit.products import (
    make_deterministic_product,
    make_probabilistic_product,
)
from acacia_s2s_toolkit.verify_deterministic import verify_deterministic
from acacia_s2s_toolkit.verify_probabilistic import verify_probabilistic

__all__ = [
    # download
    "download_forecast",
    "download_hindcast",
    "download_forecast_TCtracks",
    "download_reforecast_TCtracks",
    # post-processing
    "read_netcdf",
    "align_grid",
    "set_verbose",
    "aggregate",
    "hcst_to_effective_lead_time",
    "fcst_to_effective_lead_time",
    "align_obs_to_model_time",
    "align_obs_to_product",
    # bias correction and products
    "bias_correct",
    "make_probabilistic_product",
    "make_deterministic_product",
    # verification
    "verify_deterministic",
    "verify_probabilistic",
]
