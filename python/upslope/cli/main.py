import click

from upslope.cli.archive import archive_check, archive_dem
from upslope.cli.georegistration import georegistration
from upslope.cli.loops import loops
from upslope.cli.server import serve
from upslope.cli.stations import stations, stations_loop
from upslope.cli.sync import sync, sync_loop
from upslope.cli.uw_wrf import check_layers, registration_error


@click.group()
def main() -> None:
    ...


main.add_command(sync)
main.add_command(sync_loop)
main.add_command(stations)
main.add_command(stations_loop)
main.add_command(loops)
main.add_command(serve)
main.add_command(archive_check)
main.add_command(archive_dem)
main.add_command(check_layers)
main.add_command(registration_error)
main.add_command(georegistration)


if __name__ == "__main__":
    main()
