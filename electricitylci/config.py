#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# config.py
#
##############################################################################
# REQUIRED MODULES
##############################################################################
from importlib.resources import files
import datetime
import logging
from pathlib import Path
from typing import Optional, List, Dict, Any

from pydantic import BaseModel, Field, model_validator, ConfigDict
import yaml

from electricitylci.globals import output_dir
from electricitylci.globals import COAL_MODEL_YEARS
from electricitylci.globals import ENERGY_FUTURE_YEARS
from electricitylci.globals import RENEWABLE_VINTAGES
from electricitylci.globals import NG_MODEL_YEARS
from electricitylci.globals import REM_WEIGHT_METHODS
from electricitylci.globals import NEG_REM_METHODS
from electricitylci.utils import get_logger


##############################################################################
# CLASS DEFINITIONS
##############################################################################
class ConfigurationError(ValueError):
    """Exception raised for errors in the configuration file or model specs."""
    pass


class Config(BaseModel):
    """ElectricityLCI modernized configuration and specifications class.

    Examples
    --------
    >>> from electricitylci.config import Config
    >>> config_v0 = Config.from_prompt()  # user-selection via CLI
    Select a model number to use:
        1: ELCI_2021
        2: ELCI_2022
        3: ELCI_2023
    Enter selection number: 1
    >>> config_v1 = Config.from_yaml("ELCI_1") # pre-defined by name
    >>> config_data = {
    ...     "model_name": "TEST_MODEL",
    ...     "electricity_lci_target_year": 2020,
    ...     "regional_aggregation": "BA",
    ...     "egrid_year": 2016,
    ...     "eia_gen_year": 2016,
    ...     "replace_egrid": False,
    ...     "coal_model_year": 2020,
    ...     "include_renewable_generation": True,
    ...     "renewable_vintage": 2020,
    ...     "include_netl_water": True,
    ...     "include_upstream_processes": True,
    ...     "inventories_of_interest": {"eGRID": 2016, "TRI": 2016},
    ...     "ng_model_year": 2020,
    ... }
    >>> config_v2 = Config(**config_data)  # custom-defined dict
    """
    # Support Pydantic v2 configuration dictionary
    model_config = ConfigDict(
        populate_by_name=True,
        arbitrary_types_allowed=True,
        extra="ignore"
    )

    model_name: str = Field(..., description="The chosen model name (e.g., 'ELCI_1')")
    run_stamp: str = Field(
        default_factory=lambda: datetime.datetime.now().strftime(
            "%Y%m%d_%H%M%S")
    )
    electricity_lci_target_year: int = 2026
    regional_aggregation: str = 'BA'
    egrid_year: int = 2023
    eia_gen_year: int = 2023
    replace_egrid: bool = True
    coal_model_year: int = 2023
    ng_model_year: int = 2020

    epa_api_key: Optional[str] = Field(default=None, alias="epa_cam_api")
    edx_api_key: Optional[str] = Field(default=None, alias="edx_api")
    eia_api_key: Optional[str] = Field(default=None, alias="eia_api")
    use_eia_bulk_zip: bool = False
    bypass_bulk_vintage: bool = False

    include_renewable_generation: bool = True
    renewable_vintage: int = 2020
    include_netl_water: bool = False
    include_upstream_processes: bool = True
    inventories_of_interest: Dict[str, Any] = Field(default_factory=dict)
    stewicombo_file: Optional[str] = None
    energyfutures_year: int = Field(
        default=2026,
        description="Target Energy Futures year for Canadian electricity profiles"
    )

    include_only_egrid_facilities_with_positive_generation: bool = True
    filter_on_efficiency: bool = True
    egrid_facility_efficiency_filters: Dict[str, float] = Field(default_factory=dict)
    filter_on_min_plant_percent_generation_from_primary_fuel: bool = True
    min_plant_percent_generation_from_primary_fuel_category: int = 90
    keep_mixed_plant_category: bool = False
    filter_non_egrid_emission_on_NAICS: bool = False
    efficiency_of_distribution_grid: float = 0.95

    EPA_eGRID_trading: bool = False
    net_trading: bool = True
    NETL_IO_trading_year: int = 2016
    run_post_processes: bool = True
    gen_mix_from_model_generation_data: bool = False
    calculate_uncertainty: bool = True

    use_ilcd: bool = False

    add_residual_mix: bool = False
    add_rem_product_systems: bool = False
    output_residual_mix: bool = False
    rem_weight_method: str = ""
    neg_rem_method: str = ""
    namestr_override: Path | None = None
    output_dir: Path = Field(default_factory=output_dir)

    @property
    def inventories(self) -> List[str]:
        """Returns a list of inventory names derived from inventories_of_interest."""
        return list(self.inventories_of_interest.keys())

    @property
    def namestr(self) -> Path:
        if self.namestr_override is not None:
            return str(Path(self.namestr_override))
        output_name = f"{self.model_name}_jsonld_{self.run_stamp}.zip"
        return str(Path(self.output_dir) / output_name)

    @model_validator(mode="after")
    def validate_model_specs(self) -> "Config":
        """Replaces legacy check_model_specs using Pydantic v2 validation."""
        logging.info("Checking model specs constraints...")

        # Regional aggregation checks
        if self.regional_aggregation in ["FERC", "BA", "US"] and self.EPA_eGRID_trading:
            raise ConfigurationError(
                f"EPA trading method is not compatible with selected regional aggregation - {self.regional_aggregation}"
            )
        if self.regional_aggregation != "eGRID" and self.EPA_eGRID_trading:
            raise ConfigurationError(
                f"EPA trading method is not compatible with selected regional aggregation - {self.regional_aggregation}"
            )

        # eGRID / EIA year matching checks
        if not self.replace_egrid and (self.egrid_year != self.eia_gen_year) and self.include_upstream_processes:
            raise ConfigurationError(
                f"When using egrid data and adding upstream processes, egrid_year ({self.egrid_year}) "
                f"should match eia_gen_year ({self.eia_gen_year}). This is because upstream processes "
                "use eia_gen_year to calculate fuel use. The json-ld file will not import correctly."
            )

        # Enumerated model years and vintages
        if self.coal_model_year not in COAL_MODEL_YEARS:
            raise ConfigurationError(f"The coal model year must be one of {COAL_MODEL_YEARS}; not '{self.coal_model_year}'!")

        if self.energyfutures_year not in ENERGY_FUTURE_YEARS:
            raise ConfigurationError(f"The Energy Futures year must be one of {ENERGY_FUTURE_YEARS}; not '{self.energyfutures_year}'!")

        if self.renewable_vintage not in RENEWABLE_VINTAGES:
            raise ConfigurationError(f"The renewable inventory vintage must be one of {RENEWABLE_VINTAGES}; not '{self.renewable_vintage}'!")

        if self.ng_model_year not in NG_MODEL_YEARS:
            raise ConfigurationError(f"The natural gas model year must be one of {NG_MODEL_YEARS}; not '{self.ng_model_year}'!")

        # Residual mix validation rules
        if self.add_rem_product_systems and not self.add_residual_mix:
            raise ConfigurationError("Residual mix product systems cannot be created unless `add_residual_mix` is set to true!")

        if self.output_residual_mix and not self.add_residual_mix:
            raise ConfigurationError("Residual mix data cannot be generated unless `add_residual_mix` is set to true!")

        if self.add_residual_mix:
            if self.rem_weight_method not in REM_WEIGHT_METHODS:
                raise ConfigurationError(f"The residual mix weighting method must be one of {REM_WEIGHT_METHODS}; not '{self.rem_weight_method}'!")
            if self.neg_rem_method not in NEG_REM_METHODS:
                raise ConfigurationError(f"The negative renewable allocation method must be one of {NEG_REM_METHODS}; not '{self.neg_rem_method}'!")

        logging.info("Model configuration checks passed successfully.")
        return self

    @classmethod
    def get_logger(cls, stream=True, rfh=False, str_lv='INFO', rfh_lv='DEBUG'):
        """Shortcut to creating/accessing eLCI root logger."""
        return get_logger(stream, rfh, str_lv, rfh_lv)

    @classmethod
    def list_available_models(cls) -> dict[int, str]:
        """Dynamically scan the package modelconfig directory for available models."""
        models = {}
        try:
            config_dir = files("electricitylci").joinpath("modelconfig")
        except (ModuleNotFoundError, FileNotFoundError):
            config_dir = Path(__file__).resolve().parent.joinpath("modelconfig")

        if config_dir.is_dir():
            # 1. Gather and sort the matching filenames alphabetically
            config_files = sorted(
                [item.name for item in config_dir.iterdir() if item.name.endswith("_config.yml")]
            )

            # 2. Map them to clean 1-based sequential integers
            for idx, filename in enumerate(config_files, start=1):
                model_name = filename.replace("_config.yml", "")
                models[idx] = model_name

        return models

    @classmethod
    def from_prompt(cls) -> "Config":
        """Prompts the user in the CLI to select a model and loads its config."""
        model_menu = cls.list_available_models()

        if not model_menu:
            raise ConfigurationError("No model configuration files found in package modelconfig/.")

        print("Select a model number to use:")
        for k, v in model_menu.items():
            print(f"\t{k}: {v}")

        model_num = input("Enter selection number: ").strip()

        try:
            selected_idx = int(model_num)
            model_name = model_menu[selected_idx]
            print(f"Model '{model_name}' selected.")
        except (ValueError, KeyError):
            raise ConfigurationError("You must select the menu number for an existing model.")

        return cls.from_yaml(model_name)

    @classmethod
    def from_yaml(cls, model_name: str) -> "Config":
        """Loads and validates a model spec YAML file using importlib.resources."""
        logging.info(f"Loading model specs for model: {model_name}")

        # Robust path lookup via importlib.resources (works in editable installs & zipped wheels)
        resource_path = files("electricitylci").joinpath(
            "modelconfig", f"{model_name}_config.yml"
        )

        if not resource_path.is_file():
            raise ConfigurationError(
                f"Model specs for '{model_name}' not found in package modelconfig/. "
                "Please verify the model name or create a corresponding YAML file."
            )

        with resource_path.open("r", encoding="utf-8") as f:
            specs = yaml.safe_load(f)

        specs["model_name"] = model_name
        return cls(**specs)
