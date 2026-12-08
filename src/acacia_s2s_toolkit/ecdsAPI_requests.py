# SPDX-FileCopyrightText: 2024 European Centre for Medium-Range Weather Forecasts (ECMWF)
# SPDX-License-Identifier: Apache-2.0

# script containing all relevant code for producing ecdsAPI requests.
# Imports grouped per PEP 8 (standard library, third party, local) and sorted.
# Removed unused: subprocess, acacia_s2s_toolkit, json, pandas.
import glob
import os
from collections import defaultdict
from datetime import datetime, timedelta
from importlib.metadata import version
from pathlib import Path

import cdsapi
import eccodes as ec
import numpy as np
import xarray as xr

from acacia_s2s_toolkit import argument_output, merge_lag_ensemble


def get_ecds_client():
    os.environ["CDSAPI_RC"] = os.path.expanduser("~/.cdsapirc.ecds")
    return cdsapi.Client()

def cleanup_patterns(*patterns):
    for pattern in patterns:
        for path_str in glob.glob(pattern):
            path = Path(path_str)
            if path.is_file():
                path.unlink()

def create_initial_ecdsAPI_request(fcdate,grid,area,origin,webapi_param,leadtimes):
    request_dict = {
            "class": "s2",
            "date": f"{fcdate}",
            "expver": "prod",
            "grid": f"{grid}",
            "levtype": "sfc",
            "origin": f"{origin}",
            "param": f"{webapi_param}",
            "step": f"{leadtimes}",
            "time": "00:00:00",
            "stream": "enfo",
            "type": "cf"
            }

    # add area component
    area_formatted = '/'.join(str(x) for x in area)
    request_dict['area'] = f"{area_formatted}"

    return request_dict

def request_forecast(fcdate,origin,grid,variable,area,data_format,webapi_param,leadtime_hour,period,leveltype,filename,plevs,fc_enslags,start_lt,aggregation_switch,cleanup=True):
    # import registration detailis
    client = get_ecds_client()
    dataset = "s2s-forecasts"
    # to enable lagged ensemble, loop through requested ensembles
    for lag in np.atleast_1d(fc_enslags):
        lag = int(lag)
        leadtimes, convert_fcdate = argument_output.output_formatted_leadtimes(leadtime_hour,fcdate,variable,origin,period=period,lag=lag,fc_enslags=fc_enslags) # you need to know new fcdate, but also appropriate leadtimes so all are forecasting same period
        # create initial control request
        print (f'leadtimes going in {leadtimes} at lag {lag}')
        request_dict = create_initial_ecdsAPI_request(convert_fcdate,grid,area,origin,webapi_param,leadtimes)

        # change components of request based on level type, and grid
        # if grid doesn't equal '1.5/1.5', add 'repres' dictionary item which sets the requested representation, in this case, 'll'=latitude/longitude.
        if grid != '1.5/1.5':
            # add repres
            request_dict['repres'] = 'll'

        # if a pressure level type is selected, just need to change levtype and add list of pressure levels.
        if leveltype == 'pressure':
            request_dict['levtype'] = 'pl'
            # convert plevs
            plevels = '/'.join(str(x) for x in plevs)
            request_dict['levelist'] = f"{plevels}"

        # specific change needed for pv
        if variable == 'pv':
            request_dict['levtype'] = 'pt'
            request_dict['levelist'] = '320'

        # retrieve the control forecast
        target=f'{filename}_control_{lag}'
        client.retrieve(dataset,request_dict,target)

        # then download perturbed. change type of forecast, add number of ensemble members, and change target filename
        request_dict['type'] = 'pf'

        target = f'{filename}_perturbed_{lag}' 
        client.retrieve(dataset,request_dict,target)

        # once requesting control and perturbed forecast, combine the two.
        # set forecast type in control to pf (perturbed forecast).
        set_cf_to_pf(f'{filename}_control_{lag}',f'{filename}_control2_{lag}')
       
        # get variable resolution
        time_resolution = argument_output.get_timeresolution(variable)

        control_fn = f'{filename}_control2_{lag}'
        pert_fn = f'{filename}_perturbed_{lag}'

        if leadtimes.startswith('0') and ('accumulated' in time_resolution):
            with xr.open_dataset(f'{filename}_control2_{lag}', engine='cfgrib') as control:
                step_days = control.step.astype("timedelta64[D]").astype(int)
                if 0 not in step_days:
                    print ('need to add zero time')
                    add_zero_time(f'{filename}_control2_{lag}',f'{filename}_controlZEROADDED_{lag}')
                    add_zero_time(f'{filename}_perturbed_{lag}',f'{filename}_perturbedZEROADDED_{lag}')
                    control_fn = f'{filename}_controlZEROADDED_{lag}'
                    pert_fn = f'{filename}_perturbedZEROADDED_{lag}'

        with xr.open_dataset(control_fn, engine='cfgrib') as control, \
                     xr.open_dataset(pert_fn, engine='cfgrib') as pert:

            # Add ensemble dimension to control if necessary
            if "number" not in control.dims:
                control = control.expand_dims(number=[0])
        
            # Merge control + perturbed ensemble members
            ds = xr.concat([control, pert], dim="number")
        
            # Write output
            ds.to_netcdf(f"{filename}_allens_{lag}")
        
        # merge both control and perturbed forecast
        #cmd = ["cdo","-O","merge",control_fn,pert_fn,f"{filename}_allens_{lag}",]
        #result = subprocess.run(cmd,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
        #if result.returncode != 0:
        #    print(result.stderr)
        #    raise subprocess.CalledProcessError(result.returncode, cmd, stderr=result.stderr)

        # add lag component to data
        with xr.open_dataset(f"{filename}_allens_{lag}", decode_timedelta=True) as ds:
            ds = ds.assign_coords(
                lag=("number", np.full(ds.sizes["number"], lag, dtype=np.int16))
                )
            ds.to_netcdf(f"{filename}_allens_{lag}.nc")
    
    # create new 'member' dimension based on same date. For instance, 5 members per date and three initialisations used
    # smae process following even with one forecast initialisation date to ensure same structure for all output. 
    combined_forecast = merge_lag_ensemble.merge_all_ens_members(f'{filename}',leveltype)
    
    # addition to deaccumulate accumulation field or average instantaneous or daily fields
    if aggregation_switch:
        time_resolution = argument_output.get_timeresolution(variable)
        # if daily averaged field, shift time back one day
        if time_resolution == 'averaged_24hrs':
            combined_forecast = combined_forecast.assign_coords(valid_time=combined_forecast.valid_time - np.timedelta64(24, 'h'))
            combined_forecast = combined_forecast.assign_coords(lead_time=combined_forecast.lead_time - np.timedelta64(24, 'h'))
        combined_forecast= aggregation_process(combined_forecast,variable,start_lt,period)
        time_label='time label denotes start of period'
    else:
        time_label='no change made to variable timing'

    metadata = {
            'Conventions': 'CF-1.8',
                    'title': f'{origin} Sub-seasonal Forecast',
                    # Fixed: every forecast was labelled as produced by ECMWF. Name the
                    # producing centre by its origin code, as reforecasts do.
                    'institution': origin,
                    'source': 'Downloaded via acacia_s2s_toolkit',
                    'history': 'Downloaded via acacia_s2s_toolkit',
                    'toolkit': 'acacia_s2s_toolkit',
                    'toolkit_version': version("acacia-s2s-toolkit"),
                    'forecast_initialisation_date': str(fcdate),
                    'origin': origin,
                    'grid': grid,
                    'variable': variable,
                    'leadtime_hour': ','.join(map(str, np.atleast_1d(leadtime_hour))),
                    'period': period,
                    'leveltype': leveltype,
                    'timelabel': time_label,
                    'pressure_levels': (
                        '' if plevs is None
                        else ','.join(map(str, np.atleast_1d(plevs)))
                    ),
                    'lag_ensemble_days': ','.join(
                        map(str, np.atleast_1d(fc_enslags))
                    ),
                    'aggregation_applied': str(aggregation_switch),
                    'data_format': data_format,
            }

    combined_forecast.attrs.update(metadata)
    
    for var in combined_forecast.data_vars:
        combined_forecast[var].attrs.update(metadata)

    # transposing
    combined_forecast = merge_lag_ensemble.refine_combined_array(combined_forecast,leveltype)

    combined_forecast.to_netcdf(f'{filename}.nc')

    # remove previous files
    if cleanup:
        cleanup_patterns(f"{filename}_control*",f"{filename}_perturbed*",f"{filename}_allens*",)  

def request_hindcast(fcdate,origin,grid,variable,area,data_format,webapi_param,leadtime_hour,period,leveltype,filename,plevs,rf_enslags,rf_years,start_lt,aggregation_switch,cleanup=True):
    # to enable lagged ensemble, loop through requested ensembles
    # import registration details
    client = get_ecds_client()
    dataset = "s2s-reforecasts"  
    print (rf_enslags)
    for lag in np.atleast_1d(rf_enslags):
        lag = int(lag)
        # convert fcdate
        lagged_fcdate = datetime.strptime(fcdate, '%Y%m%d')+timedelta(days=lag) # work out what the lagged fcdate is.
        convert_fcdate = lagged_fcdate.strftime('%Y%m%d') # convert that date to YYYYMMDD format

        rf_model_date, rfyears = argument_output.check_and_output_all_hc_arguments(variable,origin,convert_fcdate,rf_years) # get the reforecast model date version plus the number of reforecast years

        leadtimes, lag_fcdate_dashed_format = argument_output.output_formatted_leadtimes(leadtime_hour,convert_fcdate,variable,origin,period=period) # get the appropriate leadtimes plus the convert fcdate. For reforecast, the lag is set to zero as forecast date has already changed, additionally fc_enslags=0 as you always want full series (i.e. no trimming).

        print (leadtimes)

        # create initial control request
        request_dict = create_initial_ecdsAPI_request(lag_fcdate_dashed_format,grid,area,origin,webapi_param,leadtimes)

        # use correct reforecast model date
        request_dict['date'] = f"{rf_model_date}"

        # download reforecast, so change stream
        request_dict['stream'] = f"enfh"

        request_dict['hyear'] = [str(year) for year in rfyears]
        request_dict['hmonth'] = convert_fcdate[4:6]
        request_dict['hday']   = convert_fcdate[6:]

        # change components of request based on level type, and grid
        # if grid doesn't equal '1.5/1.5', add 'repres' dictionary item which sets the requested representation, in this case, 'll'=latitude/longitude.
        if grid != '1.5/1.5':
            # add repres
            request_dict['repres'] = 'll'

        # if a pressure level type is selected, just need to change levtype and add list of pressure levels.
        if leveltype == 'pressure':
            request_dict['levtype'] = 'pl'
            # convert plevs
            plevels = '/'.join(str(x) for x in plevs)
            request_dict['levelist'] = f"{plevels}"

        # specific change needed for pv
        if variable == 'pv':
            request_dict['levtype'] = 'pt'
            request_dict['levelist'] = '320'

        # retrieve the control forecast
        target=f'{filename}_control_{lag}'
        client.retrieve(dataset,request_dict,target)

        # then download perturbed. change type of forecast, add number of ensemble members, and change target filename
        request_dict['type'] = 'pf'

        target=f"{filename}_perturbed_{lag}"
        client.retrieve(dataset,request_dict,target)

        # once requesting control and perturbed forecast, combine the two.
        # set forecast type in control to pf (perturbed forecast).
        set_cf_to_pf(f'{filename}_control_{lag}',f'{filename}_control2_{lag}')
        
        # get variable resolution
        time_resolution = argument_output.get_timeresolution(variable)

        # adding a zero lead time if (1) zero lead time is requested, (2) an accumulated field is requested, (3) zero time step is not found when opening control dataset
        control_fn = f'{filename}_control2_{lag}'
        pert_fn = f'{filename}_perturbed_{lag}'

        if leadtimes.startswith('0') and ('accumulated' in time_resolution):
            with xr.open_dataset(f'{filename}_control2_{lag}', engine='cfgrib') as control:
                step_days = control.step.astype("timedelta64[D]").astype(int)
                if 0 not in step_days:
                    print ('need to add zero time')
                    add_zero_time(f'{filename}_control2_{lag}',f'{filename}_controlZEROADDED_{lag}')
                    add_zero_time(f'{filename}_perturbed_{lag}',f'{filename}_perturbedZEROADDED_{lag}')
                    control_fn = f'{filename}_controlZEROADDED_{lag}'
                    pert_fn = f'{filename}_perturbedZEROADDED_{lag}'

        with xr.open_dataset(control_fn, engine='cfgrib') as control, \
             xr.open_dataset(pert_fn, engine='cfgrib') as pert:
        
            # Add ensemble dimension to control if necessary
            if "number" not in control.dims:
                control = control.expand_dims(number=[0])
        
            # Merge control + perturbed ensemble members
            ds = xr.concat([control, pert], dim="number")
        
            # Write output
            ds.to_netcdf(f"{filename}_allens_{lag}")

        with xr.open_dataset(f"{filename}_allens_{lag}", decode_timedelta=True) as ds:
            ds = ds.assign_coords(
                lag=("number", np.full(ds.sizes["number"], lag, dtype=np.int16))
                )
            ds.to_netcdf(f"{filename}_allens_{lag}.nc")

    # create new 'member' dimension based on same date. For instance, 5 members per date and three initialisations used
    # same process following even with one forecast initialisation date to ensure same structure for all output. 
    combined_forecast = merge_lag_ensemble.merge_all_ens_hindcasts(f'{filename}',leveltype)

    # addition to deaccumulate accumulation field or average instantaneous or daily fields
    if aggregation_switch:
        time_resolution = argument_output.get_timeresolution(variable)
        # if daily averaged field, shift time back one day
        if time_resolution == 'averaged_24hrs':
            combined_forecast = combined_forecast.assign_coords(valid_time=combined_forecast.valid_time - np.timedelta64(24, 'h'))
            combined_forecast = combined_forecast.assign_coords(lead_time=combined_forecast.lead_time - np.timedelta64(24, 'h'))
        combined_forecast= aggregation_process(combined_forecast,variable,start_lt,period,hindcast=True)
        time_label='time label denotes start of period'
    else:
        time_label='no change made to variable timing'

    # before saving, put in request attributes
    metadata = {
        'Conventions': 'CF-1.8',
        'title': f'{origin} Sub-seasonal Reforecast',
        'institution': origin,  # Identify the forecast-producing centre using its origin code
        'data_host': 'ECMWF',   # Identify the data host separately from the forecast producer

        # Identify the data source and record when processing completed.
        'source': f'{origin} S2S reforecasts downloaded from ECMWF ECDS',
        'history': (
            f'{datetime.utcnow():%Y-%m-%dT%H:%M:%SZ} '
            'Downloaded and processed using acacia_s2s_toolkit'
        ),

        # Record the software name and version used.
        'toolkit': version("acacia-s2s-toolkit"),

        'variable': variable,
        'grid': grid,
        'leveltype': leveltype,
        'pressure_levels': (
            '' if plevs is None
            else ','.join(map(str, np.atleast_1d(plevs)))
        ),

        'forecast_initialisation_date': str(fcdate),
        # Fixed: this recorded the rf_years argument, which is "None" by default.
        # 'rfyears' holds the years actually requested.
        'reforecast_years': ','.join(map(str, np.atleast_1d(rfyears))),
        'leadtime_hour': ','.join(map(str, np.atleast_1d(leadtime_hour))),
        'lag_ensemble_days': ','.join(map(str, np.atleast_1d(rf_enslags))),
        'period': period,
        'timelabel': time_label,
        'aggregation_applied': str(aggregation_switch),
        'data_format': data_format,
    }
    
    combined_forecast.attrs.update(metadata)

    for var in combined_forecast.data_vars:
        combined_forecast[var].attrs.update(metadata)

    # transposing
    combined_forecast = merge_lag_ensemble.refine_combined_array(combined_forecast,leveltype,rf=True)
  
    combined_forecast.to_netcdf(f'{filename}.nc')

    # Remove intermediate files after saving the final NetCDF.
    # The trailing wildcard includes all timeshifted ensemble files.
    if cleanup:
        cleanup_patterns(f"{filename}_control*",f"{filename}_perturbed*",f"{filename}_allens*",f'{filename}_timeshifted*')
		
def set_cf_to_pf(input_file, output_file):
    '''
    To enable combining cf and pf forecasts
    '''
    # Open input file
    with open(input_file, 'rb') as fin,open(output_file,'wb') as fout:
        while True:
            gid = ec.codes_grib_new_from_file(fin)
            if gid is None:
                break
            # Set type from 'cf' to 'pf'
            ec.codes_set(gid, 'type', 'pf')
            ec.codes_write(gid,fout)
            ec.codes_release(gid)

def add_zero_time(input_file, output_file):
    '''
    Needed as JMA and KMA as no timestep=0 information (only used for accumulations) 
    '''
    first_messages = []
    with open(input_file, 'rb') as fin:
        first_endstep = None
        while True:
            gid = ec.codes_grib_new_from_file(fin)
            if gid is None:
                break
            endstep = ec.codes_get(gid, 'endStep')

            if first_endstep is None:
                first_endstep = endstep

            if endstep == first_endstep:
                first_messages.append(ec.codes_clone(gid))

            ec.codes_release(gid)

    with open(output_file, 'wb') as fout:
        # Write synthetic 0-0 fields first
        for gid in first_messages:
            values = ec.codes_get_values(gid)
            values[:] = 0.0
            ec.codes_set_values(gid, values)

            ec.codes_set(gid, 'startStep', 0)
            ec.codes_set(gid, 'endStep', 0)

            ec.codes_write(gid, fout)
            ec.codes_release(gid)

        # Now append original file
        with open(input_file, 'rb') as fin:
            while True:
                gid = ec.codes_grib_new_from_file(fin)
                if gid is None:
                    break
                ec.codes_write(gid, fout)
                ec.codes_release(gid)

### 
# aggregation processes. either accumulate or averaging.
###
def accumulate_single_fc(fc, start_lt, dim='valid_time'):
    if dim not in ('valid_time', 'lead_time'):
        raise ValueError("dim must be 'valid_time' or 'lead_time'")

    # Save both coordinates using exactly the same positions
    idx = {dim: slice(0, -1)}
    start_valid_times = fc['valid_time'].isel(idx)
    start_lead_times = fc['lead_time'].isel(idx)

    # Deaccumulate along chosen dimension
    fc = fc.diff(dim=dim)

    # Align both coordinates with the start of each interval
    fc = fc.assign_coords(valid_time=start_valid_times,lead_time=start_lead_times,)

    # First interval is only needed to establish the accumulation
    # at start_lt, so remove it from the output.
    if start_lt > 0:
        fc = fc.isel({dim: slice(1, None)})

    return fc


def average_single_fc(fc, period, dim='valid_time'):
    if dim not in ('valid_time', 'lead_time'):
        raise ValueError("dim must be 'valid_time' or 'lead_time'")

    # e.g. '7D' -> 7
    n_days = int(period[:-1])

    # Trim to complete periods
    n_complete = (fc.sizes[dim] // n_days) * n_days

    # Same positional selection for BOTH coordinates
    idx = {dim: slice(0, n_complete, n_days)}
    start_valid_times = fc['valid_time'].isel(idx)
    start_lead_times = fc['lead_time'].isel(idx)

    # Average along chosen dimension
    fc = (fc.isel({dim: slice(0, n_complete)}).coarsen({dim: n_days}, boundary='trim').mean())

    # Align both coordinates with the start of each averaging period
    fc = fc.assign_coords(valid_time=start_valid_times,lead_time=start_lead_times,)

    return fc

def aggregation_process(forecast,variable,start_lt,period,hindcast=False):
    # addition to deaccumulate accumulation field or average instantaneous or daily fields.
    # if accumulation field, take a difference
    # Convention:
    # time coordinate always represents the START of the period
    # represented by each value.
    time_resolution = argument_output.get_timeresolution(variable)
    if not hindcast:
        if 'accumulated' in time_resolution:
            forecast = accumulate_single_fc(forecast,start_lt,dim='valid_time')
        else:
            forecast = average_single_fc(forecast,period,dim='valid_time')
    else:
        processed_hindcasts = []
        for hc_init, hc_run in forecast.groupby('hc_init_date'):
            if 'accumulated' in time_resolution:
                hc_run_processed = accumulate_single_fc(hc_run,start_lt,dim='lead_time')
            else:
                hc_run_processed = average_single_fc(hc_run,period,dim='lead_time')
            processed_hindcasts.append(hc_run_processed)
        forecast = xr.concat(processed_hindcasts,dim='hc_init_date').sortby('hc_init_date')

    return forecast

def build_reforecast_date_groups(origin,lagged_fcdate,rf_years,):
    """
    Return request groups containing hyear, hmonth and hday.
    Each group can be submitted as one ECDS request.
    """

    rf_years = [int(year) for year in np.atleast_1d(rf_years)]

    if origin != "sbsj":
        return [
            {
                "hyear": [str(year) for year in rf_years],
                "hmonth": lagged_fcdate.strftime("%m"),
                "hday": lagged_fcdate.strftime("%d"),
            }
        ]

    selected_dates = argument_output.output_hc_lags(origin,lagged_fcdate)

    grouped_years = defaultdict(list)

    for year in rf_years:
        selected_date = selected_dates[year]
        key = (
            selected_date.strftime("%m"),
            selected_date.strftime("%d"),
        )
        grouped_years[key].append(year)

    return [
        {
            "hyear": [str(year) for year in years],
            "hmonth": month,
            "hday": day,
        }
        for (month, day), years in sorted(grouped_years.items())
    ]

