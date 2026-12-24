"""Parameter types shared by all tools, so names and meanings never differ."""

from typing import Annotated

from pydantic import Field, StringConstraints

# Stripped before the length check: a blank value would otherwise drop its filter.
MaterialNumber = Annotated[str, StringConstraints(strip_whitespace=True), Field(
    min_length=1, max_length=40, description="SAP material number, e.g. TG11.")]
OptionalMaterial = Annotated[str | None, Field(
    max_length=40, description="SAP material number, e.g. TG11.")]
PlantCode = Annotated[str, StringConstraints(strip_whitespace=True), Field(
    min_length=1, max_length=4, description="4-character plant code, e.g. 1010.")]
Plant = Annotated[str | None, Field(
    max_length=4, description="4-character plant code, e.g. 1010. Omit for all plants.")]
Customer = Annotated[str | None, Field(
    max_length=10, description="Customer number, e.g. 17100001. Not the name.")]
Supplier = Annotated[str | None, Field(
    max_length=10, description="Supplier number, e.g. 10300001. Not the name.")]
Limit = Annotated[int, Field(ge=1, le=50, description="Maximum results to return.")]
OpenOnly = Annotated[bool, Field(description="True to show only unfinished ones.")]
