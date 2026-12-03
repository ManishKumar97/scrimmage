"""Expose AirlineTools methods as module-level functions, the only shape Scrimmage can gate.

Scrimmage swaps these names for gates after this module loads. install() then points the
class at the gated versions. Nothing in tau2 is edited. The first argument is the toolkit.
"""
from tau2.domains.airline.tools import AirlineTools

NAMES = [name for name, value in vars(AirlineTools).items() if hasattr(value, "__tool__")]
get_reservation_details = AirlineTools.get_reservation_details
get_user_details = AirlineTools.get_user_details
search_direct_flight = AirlineTools.search_direct_flight
search_onestop_flight = AirlineTools.search_onestop_flight
list_all_airports = AirlineTools.list_all_airports
get_flight_status = AirlineTools.get_flight_status
calculate = AirlineTools.calculate
book_reservation = AirlineTools.book_reservation
cancel_reservation = AirlineTools.cancel_reservation
update_reservation_flights = AirlineTools.update_reservation_flights
update_reservation_baggages = AirlineTools.update_reservation_baggages
update_reservation_passengers = AirlineTools.update_reservation_passengers
send_certificate = AirlineTools.send_certificate
transfer_to_human_agents = AirlineTools.transfer_to_human_agents


def install() -> None:
    for name in NAMES:
        setattr(AirlineTools, name, globals()[name])
