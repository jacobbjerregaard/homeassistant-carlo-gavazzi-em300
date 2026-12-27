"""Config flow for the Carlo Gavazzi EM/ET300 energy meter integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    CONF_SCAN_INTERVAL,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .api.device import Em300Device, Em300DeviceInfo
from .api.exception import Em300Exception, ModbusPortException
from .api.models import Series, series_from_value
from .connection import async_client_from_config
from .const import (
    BAUDRATE_OPTIONS,
    BYTESIZE_OPTIONS,
    CONF_BAUDRATE,
    CONF_BYTESIZE,
    CONF_FIRMWARE,
    CONF_FRAMER,
    CONF_MODEL,
    CONF_PARITY,
    CONF_SERIAL_NUMBER,
    CONF_SERIAL_PORT,
    CONF_SERIES,
    CONF_STOPBITS,
    CONF_TRANSPORT,
    DEFAULT_ADDRESS,
    DEFAULT_BAUDRATE,
    DEFAULT_BYTESIZE,
    DEFAULT_FRAMER,
    DEFAULT_PARITY,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_STOPBITS,
    DEFAULT_TCP_PORT,
    DOMAIN,
    MAX_ADDRESS,
    MAX_SCAN_INTERVAL,
    MIN_ADDRESS,
    MIN_SCAN_INTERVAL,
    STOPBITS_OPTIONS,
    FramerOption,
    ParityOption,
    Transport,
)
from .options_flow import Em300OptionsFlowHandler

_LOGGER = logging.getLogger(__name__)


def _int_box(minimum: int, maximum: int) -> vol.All:
    """Build a numeric text box validated to an ``int`` in range."""
    return vol.All(
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=minimum,
                max=maximum,
                step=1,
                mode=selector.NumberSelectorMode.BOX,
            )
        ),
        vol.Coerce(int),
    )


def _select(options: list[str], translation_key: str) -> selector.SelectSelector:
    """Build a translated dropdown over a fixed set of string options."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options,
            mode=selector.SelectSelectorMode.DROPDOWN,
            translation_key=translation_key,
        )
    )


def _int_select(options: list[int]) -> vol.All:
    """Build a dropdown over a fixed set of integers.

    A ``SelectSelector`` only accepts strings, but these settings are integers
    everywhere else -- in the defaults fed back into the form, in the stored
    entry and in what pymodbus expects. So the value is stringified on the way
    in and coerced back on the way out, and the integer type never leaks into
    the rest of the integration.
    """
    return vol.All(
        vol.Coerce(str),
        selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[str(option) for option in options],
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        ),
        vol.Coerce(int),
    )


def _common_schema(defaults: dict[str, Any]) -> dict:
    """Build the address and scan-interval fields shared by both transports."""
    return {
        vol.Required(
            CONF_ADDRESS, default=defaults.get(CONF_ADDRESS, DEFAULT_ADDRESS)
        ): _int_box(MIN_ADDRESS, MAX_ADDRESS),
        vol.Required(
            CONF_SCAN_INTERVAL,
            default=defaults.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        ): _int_box(MIN_SCAN_INTERVAL, MAX_SCAN_INTERVAL),
    }


def serial_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    """Build the RS485 connection form."""
    defaults = defaults or {}
    return vol.Schema(
        {
            vol.Required(
                CONF_SERIAL_PORT, default=defaults.get(CONF_SERIAL_PORT, "")
            ): selector.TextSelector(),
            vol.Required(
                CONF_BAUDRATE, default=defaults.get(CONF_BAUDRATE, DEFAULT_BAUDRATE)
            ): _int_select(BAUDRATE_OPTIONS),
            vol.Required(
                CONF_PARITY, default=defaults.get(CONF_PARITY, DEFAULT_PARITY)
            ): _select(list(ParityOption), "parity"),
            vol.Required(
                CONF_STOPBITS, default=defaults.get(CONF_STOPBITS, DEFAULT_STOPBITS)
            ): _int_select(STOPBITS_OPTIONS),
            vol.Required(
                CONF_BYTESIZE, default=defaults.get(CONF_BYTESIZE, DEFAULT_BYTESIZE)
            ): _int_select(BYTESIZE_OPTIONS),
            **_common_schema(defaults),
        }
    )


def tcp_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    """Build the Modbus-over-TCP connection form."""
    defaults = defaults or {}
    return vol.Schema(
        {
            vol.Required(
                CONF_HOST, default=defaults.get(CONF_HOST, "")
            ): selector.TextSelector(),
            vol.Required(
                CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_TCP_PORT)
            ): _int_box(1, 65535),
            vol.Required(
                CONF_FRAMER, default=defaults.get(CONF_FRAMER, DEFAULT_FRAMER)
            ): _select(list(FramerOption), "framer"),
            **_common_schema(defaults),
        }
    )


class Em300ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the initial setup of an EM/ET300 meter."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> Em300OptionsFlowHandler:
        """Return the options flow for adjusting the poll interval."""
        return Em300OptionsFlowHandler()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask how the meter is reached."""
        return self.async_show_menu(
            step_id="user",
            menu_options=[Transport.SERIAL, Transport.TCP],
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change how an already-configured meter is reached.

        Offers the transport menu again, so a meter can also be moved between
        RS485 and a TCP gateway without losing its history.
        """
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=[Transport.SERIAL, Transport.TCP],
        )

    async def async_step_serial(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect and validate RS485 connection settings."""
        return await self._async_step_transport(
            Transport.SERIAL, serial_schema, user_input
        )

    async def async_step_tcp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect and validate Modbus TCP connection settings."""
        return await self._async_step_transport(Transport.TCP, tcp_schema, user_input)

    async def _async_step_transport(
        self,
        transport: Transport,
        schema_builder,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Show a transport form, then try to talk to the meter behind it."""
        reconfiguring = self.source == SOURCE_RECONFIGURE

        if user_input is None:
            # Prefill from the entry being reconfigured. Switching transport
            # is allowed, and the schema builders fall back to their defaults
            # for any key the old transport did not store.
            defaults = (
                dict(self._get_reconfigure_entry().data) if reconfiguring else None
            )
            return self.async_show_form(
                step_id=transport, data_schema=schema_builder(defaults)
            )

        data = {CONF_TRANSPORT: transport, **user_input}

        try:
            info = await self._async_probe(data, self._stored_series())
        except ModbusPortException as err:
            _LOGGER.debug("Serial port rejected: %s", err)
            errors = {"base": "invalid_port"}
        except (Em300Exception, OSError, TimeoutError) as err:
            _LOGGER.debug("Could not reach the meter: %s", err)
            errors = {"base": "cannot_connect"}
        else:
            if reconfiguring:
                return await self._async_reconfigure_entry(data, info)
            return await self._async_create_entry(data, info)

        return self.async_show_form(
            step_id=transport,
            data_schema=schema_builder(user_input),
            errors=errors,
        )

    async def _async_probe(
        self, data: dict[str, Any], fallback_series: Series | None = None
    ) -> Em300DeviceInfo:
        """Connect to the meter described by ``data`` and identify it.

        The connection is always closed again; setup opens its own.
        ``fallback_series`` is the series the entry remembers from an earlier
        setup, so a reconfigure whose identification read fails cannot forget
        it and widen the register set on the next reload.
        """
        client = await async_client_from_config(self.hass, data)
        device = Em300Device(client)
        try:
            await device.connect()
            return await device.identify(fallback_series=fallback_series)
        finally:
            device.close()

    def _stored_series(self) -> Series | None:
        """Return the series the entry being reconfigured remembers, if any.

        Only a reconfigure has an entry to remember from; a fresh flow gets
        ``None``, exactly as before. An unparseable stored value parses to
        ``None`` too, which ``identify`` treats as "not identified".
        """
        if self.source != SOURCE_RECONFIGURE:
            return None
        return series_from_value(self._get_reconfigure_entry().data.get(CONF_SERIES))

    async def _async_create_entry(
        self, data: dict[str, Any], info: Em300DeviceInfo
    ) -> ConfigFlowResult:
        """Record what the meter reported and create the entry."""
        unique_id = info.serial_number or self._fallback_unique_id(data)
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()

        name = (
            f"{info.model} {info.serial_number}".strip()
            if (info.serial_number)
            else info.model
        )

        return self.async_create_entry(
            title=name, data={**self._device_data(data, info), CONF_NAME: name}
        )

    @staticmethod
    def _device_data(data: dict[str, Any], info: Em300DeviceInfo) -> dict[str, Any]:
        """Combine the connection settings with what the meter reported."""
        return {
            **data,
            CONF_MODEL: info.model,
            CONF_SERIAL_NUMBER: info.serial_number,
            CONF_FIRMWARE: info.firmware,
            CONF_SERIES: info.series,
        }

    async def _async_reconfigure_entry(
        self, data: dict[str, Any], info: Em300DeviceInfo
    ) -> ConfigFlowResult:
        """Point an existing entry at the meter that was just probed.

        When both the entry and the meter report a serial number, that is the
        meter's identity and it has to match: changing where an entry points
        is a reconfiguration, pointing it at a *different* meter is a mistake
        that would silently graft one meter's history onto another.

        Meters that do not implement the serial-number block have no identity
        beyond where they live -- which is exactly what is being changed here
        -- so there is nothing to check.

        The entry keeps its original unique id either way. Entity ids are
        derived from it, and changing it would orphan every entity along with
        its history.
        """
        entry = self._get_reconfigure_entry()
        stored_serial = entry.data.get(CONF_SERIAL_NUMBER)

        if stored_serial and info.serial_number != stored_serial:
            return self.async_abort(
                reason="wrong_meter",
                description_placeholders={
                    "expected": stored_serial,
                    "found": info.serial_number or "none",
                },
            )

        return self.async_update_reload_and_abort(
            entry, data_updates=self._device_data(data, info)
        )

    @staticmethod
    def _fallback_unique_id(data: dict[str, Any]) -> str:
        """Identify the meter by where it lives when it has no serial number.

        Older meters do not implement the serial-number block. Two meters on
        the same bus still differ by Modbus address, and two buses differ by
        port or host, so this stays unique in practice.
        """
        address = data.get(CONF_ADDRESS, DEFAULT_ADDRESS)
        if data[CONF_TRANSPORT] == Transport.TCP:
            return f"{data[CONF_HOST]}:{data[CONF_PORT]}:{address}"
        return f"{data[CONF_SERIAL_PORT]}:{address}"
