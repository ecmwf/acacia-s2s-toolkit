# SPDX-FileCopyrightText: 2024 European Centre for Medium-Range Weather Forecasts (ECMWF)
# SPDX-License-Identifier: Apache-2.0

# download sub-seasonal reforecast from S2S Database
# Imports grouped per PEP 8 (standard library, third party, local) and sorted.
# Fixed: ecdsAPI_requestsV2 does not exist; now uses ecdsAPI_requests.
import datetime
import os
import sys
import warnings  # Added: used for the GRIB output warning

import numpy as np
import xarray as xr

from acacia_s2s_toolkit import (
    argument_check,
    argument_output,
    download_S2SMJO_indices,  # Added: needed for MJO reforecasts
    download_S2Stc_tracks,
    ecdsAPI_requests,
    grid_functions,
)

# this is for sphinx - only functions listed here will have entries in readthedocs API
__all__ = ["download_hindcast"]

class SuppressOutput:
    """Context manager to silence stdout/stderr (for ECMWF WebAPI logs)."""
    def __enter__(self):
        self._stdout = sys.stdout
        self._stderr = sys.stderr
        sys.stdout = open(os.devnull, 'w')
        sys.stderr = open(os.devnull, 'w')
        return self

    def __exit__(self, exc_type, exc, tb):
        sys.stdout.close()
        sys.stderr.close()
        sys.stdout = self._stdout
        sys.stderr = self._stderr
        # If an exception happened, return False so Python re-raises it (with logs visible next time)
        return False

def download_hindcast(variable,
                      model='ECMWF',
                      fcdate=None,
                      start_lt=0,
                      end_lt=None,
                      period='1D',
                      country_name=None,
                      region_name=None,
                      # Changed: default was [90, -180, -90, 180]; None still means global.
                      bbox_bounds=None,
                      plevs=None,
                      filename=None,
                      data_save_dir=None,
                      data_format="netcdf",
                      grid="1.5x1.5",
                      rf_enslags=None,
                      rf_years=None,
                      overwrite=False,
                      verbose=True,
                      cleanup=True,
                      # Added: replaces country_name, region_name and bbox_bounds (see
                      # docstring). Kept last so positional calls do not shift.
                      area=None,
                      # Added: for TC_TRACKS and MJO only (see docstring). Kept last so
                      # positional calls do not shift.
                      use_latest_available=True):

    """
    Overarching function that will download hindcast data from ECDS.

    Parameters
    ----------
    variable : str
        Variable to download.
    model : str
        Forecast model name (default = 'ECMWF').
    fcdate : str, optional
        Forecast initialization date in YYYYMMDD format. If None, today's UTC
        date is used and rolled back until a valid forecast date is found.
    plevs : int or list[int], optional
        Pressure level(s), where applicable.
    area : str or list[float], optional
        A predefined region name, a country name, or a box given as
        [north, west, south, east]. Default: the whole globe.
    country_name, region_name, bbox_bounds : optional
        Deprecated; use ``area``.
    filename : str, optional
        Output filename without or with extension.
    data_save_dir : str, optional
        Directory where the downloaded file will be saved.
    data_format : str
        "netcdf" or "grib". Changed: the saved file is always NetCDF, and "grib"
        now gives a warning saying so.
    grid : str
        Grid resolution as "dlonxdlat", e.g. "1.5x1.5".
    rf_years : optional
        Hindcast years passed to downstream request logic.
    rf_enslags : optional
        Hindcast ensemble lag selection passed to downstream request logic.
    overwrite : bool
        If False and file exists already, skip the download.
    verbose : bool
        If True, print diagnostic information.
    use_latest_available : bool
        Only used for "TC_TRACKS" and "MJO". True (default): if the reforecast files
        for fcdate are not on the ECMWF server yet, download the latest earlier date
        that is, and show a warning. Lags that end up on the same file are
        downloaded once. The dates asked for and used are saved in the file's
        attributes "requested_forecast_date" and "forecast_dates_used". False:
        raise an error instead.

    Returns
    -------
    str
        Path to the saved NetCDF file.

    Raises
    ------
    RuntimeError
        Added: if the download finished without writing that file.
    """

    # Normalise grid for downstream request code
    grid_for_request = grid.replace("x", "/")

    # Changed: area selection now lives in grid_functions.resolve_area. It accepts
    # the new 'area' argument and, with a warning, the three older arguments.
    bbox_bounds, country_name, region_name = grid_functions.resolve_area(
        area, country_name, region_name, bbox_bounds
    )

    # Snap bbox to the nearest valid global model grid while ensuring
    # the requested domain remains fully contained.
    original_bbox_bounds = list(map(float, bbox_bounds))
    bbox_bounds = grid_functions.snap_bbox_to_grid_containing(bbox_bounds, grid=grid)
    bbox_bounds = [float(x) for x in bbox_bounds]

    # Date handling with rollback to get the latest available forecast
    if fcdate is None:
        fcdate = datetime.datetime.utcnow().strftime("%Y%m%d")

    # Make sure only uppercase model name is used if needed
    model = model.upper() if any(c.islower() for c in model) else model
    origin_id = argument_output.output_originID(model, fcdate)

    while True:
        try:
            argument_check.check_fcdate(fcdate, origin_id)
            break
        except ValueError:
            old_date = fcdate
            fcdate = (
                datetime.datetime.strptime(fcdate, "%Y%m%d")
                - datetime.timedelta(days=1)
            ).strftime("%Y%m%d")
            if verbose:
                print(f"[INFO] {old_date} not valid, rolling back to {fcdate}...")
 
    # convert start_lt to leadtime if dayofweek
    start_lt = argument_output.convert_dayofweek_to_leadtime(fcdate, start_lt)

    # if leadtime_hour is set, no aggregation!
    aggregation_switch = True

    # Get parameters
    leveltype, plevs, webapi_param, ecds_varname, origin_id, leadtime_hour, fc_enslags = (
        argument_output.check_and_output_all_fc_arguments(
            variable,
            model,
            fcdate,
            bbox_bounds,
            data_format,
            grid_for_request,
            plevs,
            start_lt,
            end_lt,
            period,
            fc_enslags=0
        )
    )

    if rf_enslags is None:
        rf_enslags = argument_output.output_hc_lags(origin_id, fcdate)

    # Filename construction
    if filename is None:
        plev_str = ""
        if plevs is not None:
            plevs = [plevs] if isinstance(plevs, int) else plevs
            if len(plevs) == 1:
                plev_str = f"_{plevs[0]}hPa"
            else:
                plev_str = f"_{plevs[0]}-{plevs[-1]}hPa"

        if country_name:
            filename = f"{variable}_{model}_{fcdate}{plev_str}_{country_name.strip().lower().replace(' ', '')}_hc"
        elif region_name:
            filename = f"{variable}_{model}_{fcdate}{plev_str}_{region_name}_hc"
        else:
            north, west, south, east = bbox_bounds
            bounds_str = (
                f"{grid_functions.format_coord(north, lat=True)}_{grid_functions.format_coord(west, lat=False)}_"
                f"{grid_functions.format_coord(south, lat=True)}_{grid_functions.format_coord(east, lat=False)}"
            )
            filename = f"{variable}_{model}_{fcdate}{plev_str}_{bounds_str}_hc"

    # Add extension
    filename_save = filename
    # Fixed: the output is always written as NetCDF. For data_format="grib" the path
    # returned ended in .grib, but the file on disk was "<name>.grib.nc".
    if data_format.lower() == "grib":
        warnings.warn(
            "data_format='grib': the processed output is still written as NetCDF (.nc).",
            UserWarning,
            stacklevel=2,
        )
        filename_save = filename_save.removesuffix(".grib")
    ext = ".nc"
    if not filename_save.endswith(ext):
        filename_save = f"{filename_save}{ext}"

    # Ensure save directory
    if data_save_dir is not None:
        os.makedirs(data_save_dir, exist_ok=True)
        filename_save = os.path.join(data_save_dir, os.path.basename(filename_save))

    print("[DEBUG] Hindcast download request")
    print(f"   Model               : {model}")
    print(f"   Target grid         : {grid}")
    print(f"   Variable            : {variable}")
    print(f"   Pressure levels     : {plevs}")
    print(f"   Forecast date       : {fcdate}")

    if country_name is not None:
        print(f"   Requested country   : {country_name}")
    elif region_name is not None:
        print(f"   Requested region    : {region_name}")

    print(f"   Requested bbox      : {original_bbox_bounds}")
    print(f"   Selected bbox       : {bbox_bounds}")
    print(f"   Output file         : {filename_save}")

    # Skip download if file exists
    if os.path.exists(filename_save) and not overwrite:
        print(f"[INFO] File already exists: {filename_save}, skipping download.")
        return filename_save

    # Downstream request code expects path without .nc at this stage
    filename__save = filename_save
    if filename_save.endswith(".nc"):
        filename_save = filename_save[:-3]

    if verbose:
        print(f"[INFO] Downloading {variable} (plevs={plevs}) for {country_name or region_name or bbox_bounds}")
        print(f"[INFO] Saving as {filename_save}")

    try:
        # Fixed: the calls below used the non-existent ecdsAPI_requestsV2.
        # Fixed: MJO was sent to the gridded ECDS request. It comes from text files on
        # the S2S auxiliary server, so it now has its own branch, as in download_forecast.
        if variable not in ['TC_TRACKS','MJO']:
            if verbose:
                ecdsAPI_requests.request_hindcast(fcdate,origin_id,grid_for_request,variable,bbox_bounds,data_format,
                                                      webapi_param,leadtime_hour,period,leveltype,filename_save,plevs,
                                                      rf_enslags,rf_years,start_lt,aggregation_switch,cleanup=cleanup)
            else:
                with SuppressOutput():
                    ecdsAPI_requests.request_hindcast(fcdate,origin_id,grid_for_request,variable,bbox_bounds,data_format,
                                                      webapi_param,leadtime_hour,period,leveltype,filename_save,plevs,
                                                      rf_enslags,rf_years,start_lt,aggregation_switch,cleanup=cleanup)
        elif variable == 'TC_TRACKS':
            if verbose:
                download_S2Stc_tracks.download_reforecast_TCtracks(
                    fcdate,
                    model,
                    origin_id,
                    leadtime_hour,
                    filename_save,
                    rf_enslags,
                    rf_years,
                    # Fixed: this required argument was missing, so every track reforecast
                    # raised TypeError. False keeps each storm's original times, matching
                    # gridded reforecasts (see align_to_nominal_forecast_time).
                    fc_time=False,
                    use_latest_available=use_latest_available,
                )
            else:
                with SuppressOutput():
                    download_S2Stc_tracks.download_reforecast_TCtracks(
                        fcdate,
                        model,
                        origin_id,
                        leadtime_hour,
                        filename_save,
                        rf_enslags,
                        rf_years,
                        # Fixed: this required argument was missing, so every track reforecast
                        # raised TypeError. False keeps each storm's original times, matching
                        # gridded reforecasts (see align_to_nominal_forecast_time).
                        fc_time=False,
                        use_latest_available=use_latest_available,
                    )
        elif variable == 'MJO':
            # Added: call the MJO reforecast download, which nothing called before.
            if verbose:
                download_S2SMJO_indices.download_reforecast_MJO(fcdate,model,origin_id,leadtime_hour,filename_save,rf_enslags,rf_years,use_latest_available=use_latest_available)
            else:
                with SuppressOutput():
                    download_S2SMJO_indices.download_reforecast_MJO(fcdate,model,origin_id,leadtime_hour,filename_save,rf_enslags,rf_years,use_latest_available=use_latest_available)
    # Changed: removed the unused 'as e'.
    except Exception:
        print(f"[ERROR] Download failed for {filename_save}")
        raise

    # Fixed: fail clearly instead of returning the name of a file that does not exist.
    if not os.path.exists(filename__save):
        raise RuntimeError(f"Download finished but no file was written: {filename__save}")

    return filename__save

def align_to_nominal_forecast_time(rf_set):
    '''
    A function that aligns downloaded reforecast to nominal forecast date.
    '''
    lag_days = rf_set['lag'] * np.timedelta64(1,'D')
    valid_time_lagged = (rf_set.valid_time - lag_days)
    hc_nominal_init_date = (rf_set.hc_init_date - lag_days)

    rf_set = rf_set.assign_coords(hc_nominal_init_date=hc_nominal_init_date,
                                  valid_time=valid_time_lagged,)

    nominal_dates = np.unique(hc_nominal_init_date.values)

    nominal_sets = []

    for nominal_date in nominal_dates:
        # Stack each native initialisation/member combination
        subset = rf_set.stack(source_member=("hc_init_date", "member"))

        # Select the members belonging to this nominal initialisation
        mask = (subset["hc_nominal_init_date"] == nominal_date).compute()

        subset = subset.isel(source_member=np.flatnonzero(mask.values))

        # Retrieve the aligned valid-time axis.
        # It should be the same across all selected members.
        valid_time = subset["valid_time"].isel(source_member=0)

        # Sanity check: all members should have identical aligned valid times
        expected_valid_time = valid_time.broadcast_like(subset["valid_time"])

        if not np.array_equal(subset["valid_time"].values,expected_valid_time.values,):
            raise ValueError(
                f"Aligned valid times differ between members for "
                f"{nominal_date!s}"
            )

        # Preserve the original lag before resetting the stacked index
        lag = subset["lag"].reset_index("source_member", drop=True)

        # Remove coordinates inherited from the stacked dimensions
        subset = subset.reset_index("source_member", drop=True)

        subset = subset.rename(source_member="member")
        subset = subset.assign_coords(member=np.arange(subset.sizes["member"]),lag=("member", lag.values),valid_time=("lead_time", valid_time.values),)

        # Add the new nominal initialisation dimension as a single value
        subset = subset.drop_vars("hc_nominal_init_date",errors="ignore",)
        subset = subset.assign_coords(hc_nominal_init_date=np.datetime64(nominal_date))

        nominal_sets.append(subset)

    # Changed: state the current xarray defaults explicitly. xarray warns that they
    # will change, which could silently alter this result in a later version.
    result = xr.concat(nominal_sets,dim="hc_nominal_init_date",join="exact",coords="different",compat="equals",)

    # Fixed: only latitude and longitude were listed, so this raised ValueError for
    # pressure-level data (extra 'level' dimension) and MJO indices (no lat/lon).
    # '...' keeps whatever other dimensions exist, in their current order.
    output_rf_set = result.transpose("hc_nominal_init_date","member","lead_time",...)

    return output_rf_set

