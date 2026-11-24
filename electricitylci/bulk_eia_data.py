#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# bulk_eia_data.py
#
##############################################################################
# REQUIRED MODULES
##############################################################################
import datetime
import json
import logging
import os
import re
import tempfile
import time
import zipfile

import pandas as pd
import requests

from electricitylci.globals import API_SLEEP
from electricitylci.utils import check_api
from electricitylci.utils import get_ba_abbr_list
from electricitylci.utils import read_from_api
from electricitylci.utils import read_json


##############################################################################
# MODULE DOCUMENTATION
##############################################################################
__doc__ = """This module provides a function, :func:`download_EBA` to
download the bulk EIA data needed to determine the electricity trading
between balancing authority areas or between Federal Energy Regulatory
Commission regions. This electricity trading ultimately decides the
consumption mix for a given region.

Last updated:
    2026-11-24
"""
__all__ = [
    "EBA_URL",
    "EIA_API_BASE_URL",
    "MANIFEST_URL",
    "REGION_ACRONYMS",
    "VINTAGE_THRESH",
    "ba_exchange_to_df",
    "check_EBA_vintage",
    "check_json",
    "download_EBA",
    "download_EBA_manifest",
    "fetch_eia_region_cols",
    "read_bulk_api",
    "read_bulk_zip",
    "read_local_manifest_last_update",
    "read_remote_manifest_last_update",
    "row_to_df",
]


##############################################################################
# GLOBALS
##############################################################################
EBA_URL = "http://api.eia.gov/bulk/EBA.zip"
'''str : The API URL for EIA bulk data.'''
EIA_API_BASE_URL = "https://api.eia.gov/v2/"
'''str : EIA API base URL.'''
MANIFEST_URL = "http://api.eia.gov/bulk/manifest.txt"
'''str : The API URL for EIA bulk data manifest.'''
REGION_ACRONYMS = [
    'TVA', 'MIDA', 'CAL', 'CAR', 'CENT', 'ERCO', 'FLA',
    'MIDW', 'ISNE', 'NYIS', 'NW', 'SE', 'SW',
]
'''list : Region acronyms for BA-to-BA trade.'''
VINTAGE_THRESH = 30
'''int : The threshold age (in days) to trigger new bulk data download.'''


##############################################################################
# FUNCTIONS
##############################################################################
def _read_dng_api(baseurl, sub_domain, api_key, freq, start, end, ba_cols, m):
    """Return list of net gen or demand for given frequency and time period."""
    r_list = []
    if m not in ['D', 'NG']:
        raise ValueError("Metric must be either 'D' or 'NG', not '%s'!" % m)
    if freq not in ['daily', 'hourly', 'local-hourly']:
        raise ValueError(
            "Frequency must be 'daily' 'hourly' or 'local-hourly', "
            "not '%s'!" % freq)

    # For logging
    _metric = 'demand'
    if m == 'NG':
        _metric = 'net gen'

    # For demand and net gen, we only need U.S. BA areas:
    # Due to API response limits, request each BA individually.
    _is_okay = True
    for ba in ba_cols:
        _url = (
            f"{baseurl}{sub_domain}?api_key={api_key}&out=json"
            f"&frequency={freq}"
            f"&start={start}"
            f"&end={end}"
            f"&facets[respondent][]={ba}"
            f"&facets[type][]={m}"
            "&data[]=value"
        )

        # Variable idx for series ID, and add a timezone for daily downloads.
        _idx = 'H'
        if freq == 'daily':
            _idx = 'D'
            _url += "&facets[timezone][]=Central"
        elif freq == 'local-hourly':
            _idx = 'HL'

        # Make request and sleep, so as to not be a hater.
        d_json, url_tries, _ = read_from_api(_url)
        time.sleep(API_SLEEP)

        # Check for max retries
        if url_tries == 5:
            _is_okay = False

        # Check response
        d_resp = d_json.get('response', {})
        if 'warnings' in d_resp.keys():
            _is_okay = False  # something didn't work right
            logging.warning(d_resp['warnings'])
        try:
            d_tot = d_resp.get("total", 0)
            d_tot = int(d_tot)
        except:
            d_tot = 0
        logging.info("Retrieved %d %s %s entries in %d request(s)" % (
            d_tot, ba, _metric, url_tries))

        # Proceed if there is data:
        if d_tot > 0:
            # Recreate the data format of EBA.zip
            d_dict = {}
            d_dict['series_id'] = "EBA.%s-ALL.%s.%s" % (ba, m, _idx)
            # HOTFIX: Can't get rid of duplicate entries in the daily API,
            # even with timezone setting! Use dictionary for uniqueness.
            d_dict['data'] = {}
            for d in d_resp.get('data', []):
                d_dict['data'][d['period']] = d['value']
            # Convert dictionary back to list of lists
            d_dict['data'] = [[x,y] for x,y in d_dict['data'].items()]
            r_list.append(d_dict)

    return r_list, _is_okay


def _read_id_api(baseurl, sub_domain, api_key, freq, start, end):
    """Return list of interchanges at the given frequency and time period."""
    r_list = []
    d_dict = {}

    if freq not in ['daily', 'hourly', 'local-hourly']:
        raise ValueError(
            "Frequency must be 'daily' 'hourly' or 'local-hourly', "
            "not '%s'!" % freq)
    if api_key is None or api_key == '':
        raise ValueError(
            "Missing EIA API key! Register online "
            "https://www.eia.gov/opendata/"
        )

    # Provide starting values to get into the while loop.
    recs_captured = 0
    total_recs = 2
    offset = 0
    while recs_captured < (total_recs - 1):
        _url = (
            f"{baseurl}{sub_domain}?api_key={api_key}&out=json"
            f"&frequency={freq}"
            f"&start={start}"
            f"&end={end}"
            "&sort[0][column]=period"
            "&sort[0][direction]=asc"
            "&data[]=value"
            f"&offset={offset}"
            "&length=4999"
        )

        # Variable idx for series ID, and add a timezone for daily downloads.
        _idx = 'H'
        if freq == 'daily':
            _idx = 'D'
            _url += "&facets[timezone][]=Central"
        elif freq == 'local-hourly':
            _idx = 'HL'

        # Make request and sleep, so as to not be a hater.
        d_json, _, _ = read_from_api(_url)
        time.sleep(API_SLEEP)

        # Check response
        d_resp = d_json.get('response', {})
        try:
            # The total number of records available, not necessarily how
            # many you get this call.
            total_recs = d_resp.get("total", 0)
            total_recs = int(total_recs)
        except:
            total_recs = 0

        # See how many records are in this response and update your counters
        # NOTE: this is different from 'total', which is all records.
        d_rec = len(d_resp.get('data', []))
        recs_captured += d_rec
        offset = recs_captured + 1
        logging.info("Retrieved %d entries out of %d ID records" % (
            recs_captured, total_recs))

        # Proceed if you have data.
        if d_rec > 0:
            for d in d_resp.get('data', []):
                # Recreate the data format of EBA.zip
                f_ba = d['fromba']
                t_ba = d['toba']

                # Employ the same filter used in read_bulk_zip
                if f_ba not in REGION_ACRONYMS:
                    series_id = "EBA.%s-%s.ID.%s" % (f_ba, t_ba, _idx)

                    # Use d_dict to store each unique BA-BA pairing and
                    # build-out the data list. It's done this way because
                    # we know the trade regions of interest, REGION_ACRONYMS,
                    # but we don't know who they're trading with.
                    # HOTFIX: for some reason, I cannot stop duplicate
                    # entries, so use dictionary for uniqueness!
                    if series_id in d_dict.keys():
                        d_dict[series_id]['data'][d['period']] = d['value']
                    else:
                        d_dict[series_id] = {
                            'series_id': series_id,
                            'data': {}
                        }
                        d_dict[series_id]['data'][d['period']] = d['value']

    # Take the data lists and series ids and make them a list of dicts.
    for k in d_dict.keys():
        d = d_dict[k]
        # Convert dictionary to list (will likely lose sorting)
        d['data'] = [[x, y] for x, y in d['data'].items()]
        r_list.append(d)

    return r_list


def check_EBA_vintage(output_dir):
    """Compare local manifest to EIA's API for last update date for
    US Electric System Operating Data (EBA) bulk data.

    If the vintage of the local copy is too old (i.e., greater than the
    VINTAGE_THRESH), then download a new copy of the bulk data.
    """
    logging.info("Checking EBA bulk data vintage...")
    d = read_local_manifest_last_update(output_dir)
    d = datetime.datetime.fromisoformat(d)

    a = read_remote_manifest_last_update()
    a = datetime.datetime.fromisoformat(a)

    if (a-d).days > VINTAGE_THRESH:
        logging.info("Bulk data is out-of-date, requesting download...")
        download_EBA(output_dir)
    else:
        logging.info("Vintage is okay (%d days)" % (a-d).days)


def check_json(d):
    """Check that EBA.zip JSON data has info.

    If a JSON entry is missing data, send a critical logging statement.
    The consequence of using this data is that consumption mix processes
    will not be created in the JSON-LD.
    See https://github.com/NETL-RIC/ElectricityLCI/discussions/254.

    Parameters
    ----------
    d : dict
        JSON line read from EBA.zip
    """
    name = d.get('name', 'n/a')
    series = d.get('series_id', 'n/a')
    start = d.get('start', None)
    end = d.get('end', None)
    data = d.get('data', [])
    if start is None or end is None or len(data) == 0:
        logging.critical("No JSON data for %s, '%s'" % (series, name))


def download_EBA_manifest(out_file):
    """Download the EPA bulk data manifest for checking vintage.

    See `here <https://www.eia.gov/opendata/v1/bulkfiles.php>`_ for details.

    Parameters
    ----------
    out_file : str
        A file path to write the manifest text to.
        It should be a plain text file format (e.g., ends with .txt)
    """
    try:
        r = requests.get(MANIFEST_URL)
    except:
        # Gets 'no internet' errors (e.g., NameResolutionError, MaxRetryError)
        logging.error(
            "Failed to access remote manifest.txt! "
            "Check your internet connection.")
    else:
        if r.ok:
            if isinstance(out_file, str):
                output = open(out_file, 'wb')
            else:
                # See also, tempfile
                output = out_file
            try:
                output.write(r.content)
            except:
                logging.error("Failed to write manifest to file!")
            else:
                logging.debug("Wrote manifest to text.")
                output.close()
        else:
            logging.error("Failed to download EIA bulk data manifest!")


def download_EBA(output_dir):
    """Download a copy EIA's U.S. Electric System Operating Data
    from their API site (http://api.eia.gov/bulk/EBA.zip).

    Now also includes the manifest.txt file.

    Parameters
    ----------
    output_dir : str, Path
        The folder where EBA.zip should be saved.

    Returns
    -------
    tuple
        A tuple of length two.

        - str, the EBA.zip file path
        - str, the manifest.txt file path
    """
    logging.info(f"Downloading eia bulk data from {EBA_URL}...")
    r = requests.get(EBA_URL)
    os.makedirs(output_dir, exist_ok=True)
    eba_file = os.path.join(output_dir, 'EBA.zip')
    output = open(eba_file, 'wb')
    output.write(r.content)
    output.close()

    # HOTFIX: include manifest [2024-03-12; TWD]
    m_file = os.path.join(output_dir, 'manifest.txt')
    download_EBA_manifest(m_file)
    logging.info(f"complete.")
    return (eba_file, m_file)


def fetch_eia_region_cols(api_key):
    """Dynamically fetch BA short codes from the EIA facets API endpoint if needed for regional endpoints."""
    ba_cols = []
    facets_url = f"{EIA_API_BASE_URL}electricity/rto/daily-region-data/facet/respondent"
    params = {"api_key": api_key}

    try:
        resp = requests.get(facets_url, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        # Extract respondent IDs from the response facets structure
        respondents = data.get("response", {}).get("facets", [])
        ba_cols = [item["id"] for item in respondents if "id" in item]
        logging.info(
            f"Dynamically fetched {len(ba_cols)} region codes from EIA API."
        )
    except Exception as e:
        logging.warning(f"Failed to fetch region facets dynamically: {e}. Returning empty list. Consider using alternative region list.")
    return sorted(ba_cols)


def read_bulk_api(api_key, target_year, dataset_type=None):
    """Read demand, net generation, and interchange data from EIA's API.

    Parameters
    ----------
    api_key : str
        Valid EIA API key.
    target_year : int
        Year to query (e.g., 2023, 2026)
    dataset_type : str, optional
        The dataset type of interest (e.g., 'net_gen', 'demand', 'interchange');
        if left blank/None, then returns a tuple of all three.

    Returns
    -------
    list, tuple
        A list of bulk electricity operator data or a tuple of the following
        three lists:

        - list : rows associated with net generation.
        - list : rows associated with BA-to-BA interchange.
        - list : rows associated with demand.

    Notes
    -----
    For API registration, go to: https://www.eia.gov/opendata/.

    See https://github.com/NETL-RIC/ElectricityLCI/discussions/254 for details.

    The region codes used by this method are based on the following API call
    (add ?api_key=YOUR-KEY at the end):
    https://api.eia.gov/v2/electricity/rto/daily-region-data/facet/respondent
    See :func:`fetch_eia_region_cols`.
    """
    # Initialize return lists
    ng_rows, id_rows, d_rows = [], [], []

    # Define the URLs for the two sub-domains and for hourly and daily data.
    _sub_domain_h = "electricity/rto/region-data/data/"
    _sub_domain_d = "electricity/rto/daily-region-data/data/"
    _sub_domain2_h = "electricity/rto/interchange-data/data/"
    _sub_domain2_d = "electricity/rto/daily-interchange-data/data/"
    _freq = "daily" # or 'local-hourly' or 'daily'
    # NOTE: if using 'local-hourly' these times must be in timezone format!
    # NOTE: the API time filter is based on day (not hour)!
    _start = "%d-01-01" % target_year
    _end = "%d-12-31" % target_year

    # Correct URL based on frequency (daily vs hourly)
    _sub_domain = _sub_domain_h
    _sub_domain2 = _sub_domain2_h
    if _freq == 'daily':
        _sub_domain = _sub_domain_d
        _sub_domain2 = _sub_domain2_d

    # Initialize API strings and make sure API key was given.
    new_api = "https://www.eia.gov/opendata/"
    api_key = check_api(api_key, 'EIA', new_api)

    # TODO: consider having a configuration setting to force API; otherwise,
    # it is up to the end user to delete the JSON files from bulk_data to
    # prompt the API a second time (assuming success on the first run).

    ba_cols = fetch_eia_region_cols(api_key)
    if len(ba_cols) == 0:
        # More or less reproduces the `_read_ba` in eia_io_trading.py
        ba_cols = get_ba_abbr_list()

    # Get bulk demand
    if dataset_type is None or dataset_type == 'demand':
        logging.info("Querying EIA API for bulk demand data")
        d_rows, _ok = _read_dng_api(
            EIA_API_BASE_URL,
            _sub_domain,
            api_key,
            _freq,
            _start,
            _end,
            ba_cols,
            'D'
        )

    # Get bulk net generation
    if dataset_type is None or dataset_type == 'net_gen':
        logging.info("Querying EIA API for bulk net generation data")
        ng_rows, _ok = _read_dng_api(
            EIA_API_BASE_URL,
            _sub_domain,
            api_key,
            _freq,
            _start,
            _end,
            ba_cols,
            'NG'
        )

    # Get bulk interchange
    if dataset_type is None or dataset_type == 'interchange':
        logging.info("Querying EIA API for bulk interchange data")
        id_rows = _read_id_api(
            EIA_API_BASE_URL,
            _sub_domain2,
            api_key,
            _freq,
            _start,
            _end
        )

    logging.info("Finished reading EIA930 API")
    match dataset_type:
        case "net_gen":
            logging.info("Returning bulk net generation data.")
            return ng_rows
        case "interchange":
            logging.info("Returning bulk interchange data.")
            return id_rows
        case "demand":
            logging.info("Returning bulk demand data.")
            return d_rows
        case _:
            logging.info("Returning all bulk data.")
            return (ng_rows, id_rows, d_rows)


def read_bulk_zip(zip_path, bypass_bulk_vintage=True, dataset_type=None):
    """Parse EIA930 bulk operator data (EBA.zip) and convert raw JSON lines
    directly into three lists.

    Parameters
    ----------
    zip_path : str, Path
        The file path to local EBA.zip archive.
    bypass_bulk_vintage : bool, optional
        Whether to check EBA.zip vintage against server to see if it is
        outdated; if more than `VINTAGE_THRESH` days old, then automatically
        trigger re-download of the zip file.
    dataset_type : str, optional
        The dataset type requested (i.e., 'net_gen', 'interchange', or 'demand'); if left blank/None, then return all three.

    Returns
    -------
    list, tuple
        A single list or a tuple of the following three lists:

        - net generation
        - interchange
        - demand

    Notes
    -----
    Rather than replace the EBA.zip entirely, it remains a local data file
    to allow for backwards compatibility with Electricity Baseline 2016,
    which relied on this archive.

    Note that downloading EBA.zip files as of November 2026, results in a
    truncated dataset (about 18 months).

    Decoding the series ID:

    - EBA . [Region / Subregion] . [Data Metric] . [Frequency]

    Region is the core identifier, typically as balancing authority short
    code (e.g., AECI).

    Data metric is the variable type:

    - NG: net generation
    - D: demand
    - ID: interchange

    Frequency is the timezone indicator:

    - H: hourly in UTC
    - HL: hourly in local time
    - D: daily aggregates (not common in bulk ZIP)

    """
    ng_rows, id_rows, d_rows = [], [], []

    ngh_matches = r"^EBA[\S\w\d]+[^NG]\.NG\.H$"
    idh_matches = r"^EBA.+\.ID\.H$"
    dh_matches = r"^EBA.+\.D\.H$"

    zip_dir = os.path.dirname(zip_path)
    if not bypass_bulk_vintage:
        check_EBA_vintage(zip_dir)

    if not os.path.exists(zip_path) or not os.path.isfile(zip_path):
        logging.info("Downloading new EIA930 bulk zip")
        zip_path, _ = download_EBA(zip_dir)

    with zipfile.ZipFile(zip_path, 'r') as z:
        logging.info("Reading EIA930 bulk zip from file")
        with z.open('EBA.txt') as f:
            for line in f:
                f_json = json.loads(line)
                if 'series_id' in f_json and f_json.get('f', '') == 'H':
                    s_id = f_json['series_id']

                    # Only parse and append what is actually requested
                    if (dataset_type is None or dataset_type == 'net_gen') and re.search(ngh_matches, s_id):
                        check_json(f_json)
                        ng_rows.append(f_json)
                    elif (dataset_type is None or dataset_type == 'interchange') and re.search(idh_matches, s_id):
                        s_txt = s_id.split('-')[0][4:]
                        if s_txt not in REGION_ACRONYMS:
                            id_rows.append(f_json)
                    elif (dataset_type is None or dataset_type == 'demand') and re.search(dh_matches, s_id):
                        d_rows.append(f_json)

    logging.info("Finished reading EIA930 bulk zip")
    match dataset_type:
        case "net_gen":
            logging.info("Returning bulk net generation data.")
            return ng_rows
        case "interchange":
            logging.info("Returning bulk interchange data.")
            return id_rows
        case "demand":
            logging.info("Returning bulk demand data.")
            return d_rows
        case _:
            logging.info("Returning all bulk data.")
            return (ng_rows, id_rows, d_rows)


def read_local_manifest_last_update(output_dir):
    """Read the manifest.txt file from local machine for the last updated
    time stamp for the EIA's US Electric System Operating Data (EBA), else
    return date string from January 2000.

    Parameters
    ----------
    output_dir : str, Path
        The local folder where the manifest.txt file is saved.

    Returns
    -------
    str
        ISO formatted date string of the last_updated time for the EIA
        US Electric System Operating Data (EBA) bulk data.
    """
    m_file = os.path.join(output_dir, 'manifest.txt')
    # :func:`read_json` returns empty dict even if file does not exist
    d = read_json(m_file)
    d = d.get("dataset", {})
    d = d.get("EBA", {})
    # Add dummy time in case the manifest fails.
    d = d.get("last_updated", "2000-01-01T00:00:00-04:00")

    return d


def read_remote_manifest_last_update():
    """Return the last updated time stamp from EIA's US Electric System
    Operating Data (EBA) bulk data from their API, else return a date
    string from March 2023.

    Returns
    -------
    str
        ISO formatted date string of the last_updated time for the EIA
        US Electric System Operating Data (EBA) bulk data.
    """
    with tempfile.TemporaryDirectory() as temp_dir:
        m_file = os.path.join(temp_dir, "manifest.txt")
        download_EBA_manifest(m_file)
        d = read_json(m_file)
        d = d.get("dataset", {})
        d = d.get("EBA", {})
        # Add dummy time in case the manifest fails.
        d = d.get("last_updated", "2024-03-12T06:40:29-04:00")

    return d


def row_to_df(rows, data_type):
    """Turn rows of a single type from the bulk data text file into a data
    frame with the region, datetime, and data as columns.

    Parameters
    ----------
    rows : list
        rows from the EBA.txt file
    data_type : str
        name to use for the data column (e.g. demand or total_interchange)

    Returns
    -------
    pandas.DataFrame
        Data for all regions in a single df with datetimes converted to UTC.
    """
    tuple_list = []
    for row in rows:
        try:
            date_time = pd.to_datetime(
                [x[0] for x in row['data']],
                utc=True,
                format='%Y%m%dT%HZ'
            )
        except ValueError:
            try:
                date_time = pd.to_datetime(
                    [x[0]+":00" for x in row['data']],
                    format='%Y%m%dT%H%z'
                )
            except ValueError:
                try:
                    # Last ditch, try to infer the format.
                    # Also, necessary for daily data from API.
                    date_time = pd.to_datetime([x[0] for x in row['data']])
                except ValueError:
                    logging.warning(
                        "Failed to convert timestamps for %s" % (
                            row['series_id']
                        )
                    )
                    continue
        data = [x[1] for x in row['data']]
        region = row['series_id'].split('-')[0][4:]
        tuple_data = [
            x for x in zip([region]*len(date_time), list(date_time), data)]
        tuple_list.extend(tuple_data)
    df = pd.DataFrame(tuple_list, columns=["region", "datetime", data_type])

    return df


def ba_exchange_to_df(rows, data_type='ba_to_ba'):
    """
    Turn rows of a single type from the bulk data text file into a dataframe
    with the region, datetime, and data as columns

    Parameters
    ----------
    rows : list
        rows from the EBA.txt file
    data_type : str
        name to use for the data column (e.g. demand or total_interchange)

    Returns
    -------
    pandas.DataFrame
        Data for all regions in a single df with datetimes converted and UTC
    """
    tuple_list = []
    for row in rows:
        try:
            datetime = pd.to_datetime(
                [x[0] for x in row['data']],
                utc=True,
                format='%Y%m%dT%HZ'
            )
        except ValueError:
            try:
                datetime = pd.to_datetime(
                    [x[0]+"00" for x in row['data']],
                    format='%Y%m%dT%H%z'
                )
            except ValueError:
                try:
                    # For daily data from API.
                    datetime = pd.to_datetime([x[0] for x in row['data']])
                except ValueError:
                    logging.warning(
                        "Failed to convert timestamps for %s" % (
                            row['series_id']
                        )
                    )
                    continue
        data = [x[1] for x in row['data']]
        # Trim 'EBA.' from series ID
        from_region = row['series_id'].split('-')[0][4:]
        # Trim '.ID.D' from series ID
        to_region = row['series_id'].split('-')[1][:-5]
        tuple_data = [
            x for x in zip(
                [from_region]*len(datetime),
                [to_region]*len(datetime),
                datetime,
                data
            )
        ]
        tuple_list.extend(tuple_data)
    df = pd.DataFrame(
        tuple_list,
        columns=["from_region", "to_region", "datetime", data_type]
    )

    return df


##############################################################################
# MAIN
##############################################################################
if __name__=="__main__":
    from electricitylci.globals import paths

    bulk_dir = os.path.join(paths.local_path, 'eia930')
    bulk_path = os.path.join(bulk_dir, "EBA.zip")
    try:
        z = zipfile.ZipFile(bulk_path, 'r')
        with z.open('EBA.txt') as f:
            raw_txt = f.readlines()
    except FileNotFoundError:
        eba_file, m_file = download_EBA(bulk_dir)
        z = zipfile.ZipFile(eba_file, 'r')
        with z.open('EBA.txt') as f:
            raw_txt = f.readlines()
