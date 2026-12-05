"""The schemas, tables and functions every new farm database starts with.

Run once, as the farm's own role, right after the database is created -
by the plugin (database_scripts/create_new_farm.py) and by the web site's
sign-up, so a farm looks the same whichever way it was made.

Nothing here talks to a database: callers pass an ``execute(sql)``
function (the plugin's ``DB.execute_sql``, or a DB-API cursor's
``execute``).
"""
from collections.abc import Callable

LAST_YEAR = 2050
SCHEMAS = ('plant', 'harvest', 'other', 'soil', 'weather', 'spray', 'ferti')

MAKEGRID_2D_SQL = """CREATE OR REPLACE FUNCTION public.makegrid_2d (
      bound_polygon public.geometry,
      width_step integer,
      height_step integer
    )
    RETURNS public.geometry AS
    $body$
    DECLARE
      Xmin DOUBLE PRECISION;
      Xmax DOUBLE PRECISION;
      Ymax DOUBLE PRECISION;
      X DOUBLE PRECISION;
      Y DOUBLE PRECISION;
      NextX DOUBLE PRECISION;
      NextY DOUBLE PRECISION;
      CPoint public.geometry;
      sectors public.geometry[];
      i INTEGER;
      SRID INTEGER;
    BEGIN
      Xmin := ST_XMin(bound_polygon);
      Xmax := ST_XMax(bound_polygon);
      Ymax := ST_YMax(bound_polygon);
      SRID := ST_SRID(bound_polygon);

      Y := ST_YMin(bound_polygon); --current sector's corner coordinate
      i := -1;
      <<yloop>>
      LOOP
        IF (Y > Ymax) THEN
            EXIT;
        END IF;

        X := Xmin;
        <<xloop>>
        LOOP
          IF (X > Xmax) THEN
              EXIT;
          END IF;

          CPoint := ST_SetSRID(ST_MakePoint(X, Y), SRID);
          NextX := ST_X(ST_Project(CPoint::geography, $2, radians(90))::geometry);
          NextY := ST_Y(ST_Project(CPoint::geography, $3, radians(0))::geometry);

          i := i + 1;
          sectors[i] := ST_MakeEnvelope(X, Y, NextX, NextY, SRID);

          X := NextX;
        END LOOP xloop;
        CPoint := ST_SetSRID(ST_MakePoint(X, Y), SRID);
        NextY := ST_Y(ST_Project(CPoint::geography, $3, radians(0))::geometry);
        Y := NextY;
      END LOOP yloop;

      RETURN ST_Collect(sectors);
    END;
    $body$
    LANGUAGE 'plpgsql';"""


def schemas_sql() -> str:
    return '\n'.join(f'create schema {name};' for name in SCHEMAS)


def fields_table_sql(first_year: int) -> str:
    """The fields table has one text column per year (_2024, _2025, ...)
    from the farm's first year to LAST_YEAR, holding that year's crop."""
    if not isinstance(first_year, int) or not 1900 <= first_year <= LAST_YEAR:
        raise ValueError(f'first_year must be a year up to {LAST_YEAR}, got {first_year!r}')
    years = ''.join(f'_{year} text,\n            ' for year in range(first_year, LAST_YEAR + 1))
    return f"""CREATE table fields(field_row_id serial,
            field_name text COLLATE pg_catalog."default" NOT NULL,
            years text,
            polygon geometry(Polygon,4326),{years}CONSTRAINT p_key_field PRIMARY KEY (field_row_id),
            CONSTRAINT field_name UNIQUE (field_name))"""


OTHER_TABLES_SQL = (
    """CREATE table crops(row_id serial,
            crop_name text COLLATE pg_catalog."default" NOT NULL,
            CONSTRAINT p_key_crop PRIMARY KEY (row_id),
            CONSTRAINT crop_name UNIQUE (crop_name))""",
    """CREATE table plant.manual(field text,
            crop text,
            date_ date,
            date_text text,
            variety text,
            spacing text,
            seed_rate text,
            saw_depth text,
            other text,
            table_ text)""",
    """create table ferti.manual(field text,
            crop text,
            date_ date,
            date_text text,
            variety text,
            rate text,
            nutrient text NOT NULL DEFAULT 'N',
            saw_depth text,
            other text,
            table_ text)""",
    """create table spray.manual(field text,
            crop text,
            date_ date,
            date_text text,
            variety text,
            rate text,
            wind_speed text,
            wind_dir text,
            other text,
            table_ text)""",
    """create table harvest.manual(field text,
            crop text,
            date_ date,
            date_text text,
            total_yield text,
            yield text,
            other text,
            table_ text)""",
    """create table other.plowing_manual(field text,
            date_ date,
            depth text,
            other text)""",
    """create table other.harrowing_manual(field text,
            date_ date,
            depth text,
            other text)""",
    """create table soil.manual(field text,
            date_ date,
            date_text text,
            clay text,
            humus text,
            ph text,
            rx text,
            other text,
            table_ text)""",
)


def table_statements(first_year: int) -> list[str]:
    return [fields_table_sql(first_year), *OTHER_TABLES_SQL]


def init_farm(execute: Callable[[str], object], first_year: int) -> None:
    """Create everything a new, empty farm database needs. ``execute`` runs
    one SQL statement; commit afterwards (the plugin's execute_sql already
    does)."""
    statements = [MAKEGRID_2D_SQL, schemas_sql(), *table_statements(first_year)]
    for statement in statements:
        execute(statement)
