# Mapping DBC to model: an example for S/R and C/S

`mapping.xlsx` is the file to copy; `mapping.csv` holds the same rows for a text editor. Every row has a note.
All data is synthetic.

| What the model has | Interface | Data Element |
|---|---|---|
| S/R: port `RP_Vehicle`, data element `Speed` | `RP_Vehicle` | `Speed` |
| C/S: port `RP_IoHwAb`, operation `DIO_Get`, OUT argument `Level` | `RP_IoHwAb` | `DIO_Get_Level` |
| C/S: the return value of the same operation | `RP_IoHwAb` | `DIO_Get_return` |

- Only the joined name `INTERFACE_ELEMENT` counts. For an operation in a message such as `RP_IoHwAb_DIO_Get has no
  provider` append `_ARGUMENT` or `_return` to that name and cut it at any `_`.
- A service port that the SWC does not delegate to the composition has the name of the SWC instance in front:
  operation `GetValue` of port `ActiveTimeSrv` in the instance `Control_SWC` is `Control_SWC_ActiveTimeSrv` +
  `GetValue_Value`. The import report and the assumptions show the full name.
- Fill in either **CAN Signal** or **Constant**. **Value Map** (`CAN=model`) and then **Formula** (`/10`, `x*2+1`)
  change a CAN value. Both give physical values; the CompuMethod of the model turns them into raw ones.
- IN arguments come from the code and are never mapped. Records and arrays cannot be mapped; give them in `responses`
  of the project file.
- An operation without a row, here `RP_Dem_SetEventStatus`, is answered with status 0 and zero data, and the run
  lists it as an assumption. So is an S/R input without a row, which keeps its initial value.
- On a return value other than 0 the caller keeps its own data, as with a real RTE.

Run it with `python sil.py examples/mapping/project.json --scenario examples/mapping/drive.json`, or open
`project.json` in the Studio. The log lasts one second: the car drives, the I/O driver reports a fault from 400 to 500 ms, and
a plug is detected from 700 ms. The run ends as NOT CHECKED, because nothing is compared.

`plug.json` is a test case for the same project: it sets speed, limit and plug in steps and expects the allowed speed. Run it
with `--scenario examples/mapping/plug.json`; it passes without a log or a DBC.

`python scripts/make_mapping_example.py` writes `mapping.xlsx` and `drive.blf` again after a change of `mapping.csv`.
