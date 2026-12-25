from datetime import datetime

from sqlalchemy import select

from app.models import RegistrationMatch, Vehicle, VehicleAlias
from app.registration import one_edit, registration_key


class Resolver:
    def __init__(self, session, owner_id, min_len, tally):
        self.session = session
        self.owner_id = owner_id
        self.min_len = int(min_len)
        self.tally = tally
        self.cars = {}
        self.created = set()
        self.vehicles = {}
        for vehicle in session.scalars(select(Vehicle).where(Vehicle.owner_id == owner_id)):
            self.cars[vehicle.registration_key] = vehicle
            self.vehicles[vehicle.id] = vehicle
        self.aliases = {}
        for alias in session.scalars(
            select(VehicleAlias).where(
                VehicleAlias.owner_id == owner_id, VehicleAlias.removed_at.is_(None)
            )
        ):
            self.aliases[alias.alias_key] = self.vehicles[alias.vehicle_id]
        self.matches = {}
        for match in session.scalars(
            select(RegistrationMatch).where(RegistrationMatch.owner_id == owner_id)
        ):
            self.matches[(match.registration_key, match.candidate_vehicle_id)] = match

    def add_car(self, vehicle):
        self.cars[vehicle.registration_key] = vehicle
        self.vehicles[vehicle.id] = vehicle
        self.created.add(vehicle.registration_key)

    def _candidates(self, key):
        found = {}
        if len(key) >= self.min_len:
            for other, vehicle in list(self.cars.items()) + list(self.aliases.items()):
                if other in self.created:
                    continue
                if len(other) >= self.min_len and one_edit(key, other):
                    found[vehicle.id] = vehicle
        return list(found.values())

    def resolve(self, raw):
        key = registration_key(raw)
        if not key:
            return "invalid", None
        if key in self.cars:
            return "car", self.cars[key]
        if key in self.aliases:
            return "car", self.aliases[key]
        pending = []
        for candidate in self._candidates(key):
            match = self.matches.get((key, candidate.id))
            if match is None or match.status == "pending":
                pending.append((candidate, match))
        if not pending:
            return "new", None
        for candidate, match in pending:
            if match is None:
                match = RegistrationMatch(
                    owner_id=self.owner_id,
                    registration_key=key,
                    raw_registration=raw[:32],
                    candidate_vehicle_id=candidate.id,
                    status="pending",
                    rows_held=0,
                    created_at=datetime.now(),
                )
                self.session.add(match)
                self.matches[(key, candidate.id)] = match
                self.tally.new_matches.append(match)
            match.rows_held += 1
        return "held", pending[0][0]
