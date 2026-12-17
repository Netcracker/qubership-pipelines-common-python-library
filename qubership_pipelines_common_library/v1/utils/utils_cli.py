import logging
import os
import re
import sys
import click

from qubership_pipelines_common_library.v1.execution.exec_logger import ExecutionLogger
from qubership_pipelines_common_library.v1.utils.utils_string import UtilsString
from qubership_pipelines_common_library.v2.artifacts_finder.utils.http_trace import TRACE_LOGGER_NAME
from qubership_pipelines_common_library.v2.cli_output.cli_output import CliOutput

DEFAULT_CONTEXT_FILE_PATH = 'context.yaml'


def utils_cli(func):
    """Decorator to add CLI options for logging level, context path, CLI output mode and custom input params."""

    @click.option('--log-level', default='INFO', show_default=True,
                  type=click.Choice(['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'], case_sensitive=False),
                  help="Set the logging level")
    @click.option('--context_path', required=True, default=DEFAULT_CONTEXT_FILE_PATH, type=str, help="Path to context")
    @click.option('--folder_path', required=False, type=str, help="Path to folder with generated context")
    @click.option("--input_params", "-p", multiple=True, callback=_input_params_to_dict,
                  help="Params to use instead of context as key-values. Nested keys are supported with double-underscores or dots as separators, e.g. -p params__group__key=value")
    @click.option("--input_params_secure", "-s", multiple=True, callback=_input_params_to_dict,
                  help="Params to use instead of context as key-values. Nested keys are supported with double-underscores or dots as separators, e.g. -s params__group__key=value")
    @click.option('--cli-output-mode', default='OFF', show_default=True,
                  type=click.Choice(['OFF', 'INSECURE_PARAMS', 'SECURE_PARAMS', 'MERGED_PARAMS'], case_sensitive=False),
                  help="Set CLI Output Mode, making this execution produce only requested output_params in STDOUT instead of logs. Note that secure params would be shown unmasked!")
    @click.option('--cli-output-format', default='YAML', show_default=True,
                  type=click.Choice(['YAML', 'JSON', 'PRETTY_JSON'], case_sensitive=False),
                  help="Set CLI Output Format, configuring desired output format for output_params in STDOUT")
    @click.pass_context
    def wrapper(ctx, *args, log_level, cli_output_mode, cli_output_format, **kwargs):
        ExecutionLogger.EXECUTION_LOG_LEVEL = getattr(logging, log_level.upper(), logging.INFO)
        CliOutput.configure(cli_output_mode.upper(), cli_output_format.upper())
        _configure_global_logger(logging.getLogger(), log_level)
        _print_command_name()
        _transform_kwargs(kwargs)
        return ctx.invoke(func, *args, **kwargs)

    return wrapper


def _configure_global_logger(global_logger: logging.Logger, log_level: str):
    """Configure the global logger with a specific log level and formatter."""
    log_level_value = getattr(logging, log_level.upper(), logging.INFO)
    global_logger.setLevel(logging.DEBUG)
    # The root logger stays at DEBUG for the full log file; the HTTP trace follows the requested level instead.
    logging.getLogger(TRACE_LOGGER_NAME).setLevel(log_level_value)
    if global_logger.hasHandlers():
        global_logger.handlers.clear()
    global_logger.propagate = True

    if CliOutput.OUTPUT_MODE == CliOutput.OutputMode.OFF:
        stdout_handler = logging.StreamHandler(sys.stdout)
        stdout_handler.setLevel(log_level_value)
        if UtilsString.convert_to_bool(os.getenv('NO_RICH', False)):
            stdout_handler.setFormatter(logging.Formatter(ExecutionLogger.DEFAULT_FORMAT))
        else:
            from qubership_pipelines_common_library.v1.utils.utils_logging import ColoredFormatter
            stdout_handler.setFormatter(ColoredFormatter(ExecutionLogger.DEFAULT_FORMAT))
        global_logger.addHandler(stdout_handler)
    else:
        global_logger.addHandler(logging.NullHandler())


def _print_command_name():
    try:
        click_context = click.get_current_context()
        command_name = click_context.command.name or click_context.info_name
    except RuntimeError:
        logging.getLogger().warning("Can't find command name.")
        command_name = ""

    display_text = f"command_name = {command_name}"
    formatted_text = f"\n{UtilsString.with_ascii_box(display_text)}\n"
    logging.info(formatted_text)


def _transform_kwargs(kwargs):
    if kwargs.get("input_params") or kwargs.get("input_params_secure"):
        kwargs.pop("context_path")


def _input_params_to_dict(ctx, param, values: tuple[str, ...]):
    result = {}
    for kvp in values:
        key, value = [item.strip() for item in kvp.split("=", 1)]
        if _validate_key(key):
            _set_item_by_path(result, key, _transform_value(value))
    return result if result else None


def _validate_key(key):
    return True


def _transform_value(value):
    return value


_KEY_PARTS_DELIMITER_PATTERN = re.compile(r'\.|__')
def _set_item_by_path(target_dict: dict, path, value):
    current_dict = target_dict
    key_parts = _KEY_PARTS_DELIMITER_PATTERN.split(path)
    for i, key in enumerate(key_parts):
        if i == len(key_parts) - 1:
            current_dict[key] = value
            break
        if not isinstance(current_dict.get(key), dict):
            current_dict[key] = {}
        current_dict = current_dict[key]
    return target_dict
