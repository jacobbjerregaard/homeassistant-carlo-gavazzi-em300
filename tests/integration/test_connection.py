"""Building a Modbus client from stored config entry data.

This is the one place a config key is mapped onto a transport argument, so a
renamed or mistyped key would silently connect with the wrong settings.
"""

from unittest.mock import patch

import pytest
from homeassistant.const import CONF_ADDRESS, CONF_HOST, CONF_PORT

from custom_components.carlo_gavazzi_em300.api.client import (
    Em300SerialClient,
    Em300TcpClient,
    validate_serial_port,
)
from custom_components.carlo_gavazzi_em300.api.exception import ModbusPortException
from custom_components.carlo_gavazzi_em300.connection import (
    async_client_from_config,
    client_from_config,
)
from custom_components.carlo_gavazzi_em300.const import (
    CONF_BAUDRATE,
    CONF_BYTESIZE,
    CONF_FRAMER,
    CONF_PARITY,
    CONF_SERIAL_PORT,
    CONF_STOPBITS,
    CONF_TRANSPORT,
    DEFAULT_TCP_PORT,
    Transport,
)


@pytest.fixture
def serial_port(tmp_path):
    """A path that exists, so the serial client will accept it."""
    port = tmp_path / "ttyUSB0"
    port.touch()
    return str(port)


class TestSerial:
    async def test_builds_a_serial_client(self, serial_port):
        client = client_from_config(
            {CONF_TRANSPORT: Transport.SERIAL, CONF_SERIAL_PORT: serial_port}
        )
        assert isinstance(client, Em300SerialClient)

    async def test_serial_settings_reach_pymodbus(self, serial_port):
        client = client_from_config(
            {
                CONF_TRANSPORT: Transport.SERIAL,
                CONF_SERIAL_PORT: serial_port,
                CONF_BAUDRATE: 19200,
                CONF_PARITY: "even",
                CONF_STOPBITS: 2,
                CONF_BYTESIZE: 7,
                CONF_ADDRESS: 3,
            }
        )

        params = client.client.comm_params
        assert params.baudrate == 19200
        # Stored spelled out, handed to pymodbus as its character.
        assert params.parity == "E"
        assert params.stopbits == 2
        assert params.bytesize == 7
        assert client.unit == 3

    async def test_serial_is_the_default_transport(self, serial_port):
        # An entry written before TCP support would have no transport key.
        client = client_from_config({CONF_SERIAL_PORT: serial_port})
        assert isinstance(client, Em300SerialClient)

    async def test_defaults_are_applied_for_missing_settings(self, serial_port):
        client = client_from_config(
            {CONF_TRANSPORT: Transport.SERIAL, CONF_SERIAL_PORT: serial_port}
        )

        params = client.client.comm_params
        assert params.baudrate == 9600
        assert params.parity == "N"
        assert client.unit == 1

    async def test_a_missing_port_is_rejected(self, hass, tmp_path):
        with pytest.raises(ModbusPortException):
            await async_client_from_config(
                hass,
                {
                    CONF_TRANSPORT: Transport.SERIAL,
                    CONF_SERIAL_PORT: str(tmp_path / "nope"),
                },
            )


class TestTcp:
    async def test_builds_a_tcp_client(self):
        client = client_from_config(
            {CONF_TRANSPORT: Transport.TCP, CONF_HOST: "192.0.2.10"}
        )
        assert isinstance(client, Em300TcpClient)

    async def test_host_port_and_address_reach_pymodbus(self):
        client = client_from_config(
            {
                CONF_TRANSPORT: Transport.TCP,
                CONF_HOST: "192.0.2.10",
                CONF_PORT: 1502,
                CONF_FRAMER: "rtu",
                CONF_ADDRESS: 5,
            }
        )

        assert client.client.comm_params.host == "192.0.2.10"
        assert client.client.comm_params.port == 1502
        assert client.unit == 5

    async def test_the_default_tcp_port_is_used(self):
        client = client_from_config(
            {CONF_TRANSPORT: Transport.TCP, CONF_HOST: "192.0.2.10"}
        )
        assert client.client.comm_params.port == DEFAULT_TCP_PORT


class TestBuiltOnTheEventLoop:
    """The path setup and the config flow take, with real pymodbus clients.

    pymodbus looks up the running event loop when a client is constructed.
    0.1.1 built the client in the executor, which has no loop, so every setup
    failed with "no running event loop" (issue #1). The other tests here call
    client_from_config directly on the loop and the integration tests patch it
    out, so neither could catch that.
    """

    async def test_a_tcp_client_is_built(self, hass):
        client = await async_client_from_config(
            hass,
            {
                CONF_TRANSPORT: Transport.TCP,
                CONF_HOST: "192.0.2.10",
                CONF_FRAMER: "rtu",
            },
        )
        assert isinstance(client, Em300TcpClient)

    async def test_a_serial_client_is_built(self, hass, serial_port):
        client = await async_client_from_config(
            hass, {CONF_TRANSPORT: Transport.SERIAL, CONF_SERIAL_PORT: serial_port}
        )
        assert isinstance(client, Em300SerialClient)

    async def test_the_serial_port_is_checked_in_the_executor(self, hass, serial_port):
        # The check touches the filesystem, so it must stay off the loop.
        with patch.object(
            hass, "async_add_executor_job", wraps=hass.async_add_executor_job
        ) as executor:
            await async_client_from_config(
                hass,
                {CONF_TRANSPORT: Transport.SERIAL, CONF_SERIAL_PORT: serial_port},
            )

        executor.assert_called_once_with(validate_serial_port, serial_port)
