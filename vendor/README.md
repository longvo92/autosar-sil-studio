# Vendored code

`can_toolbox/blf_mat/definitions.py`, `definition_tables.py` and `formula.py` read the CAN Toolbox signal definitions file.

- Source: the CAN Toolbox repository, `src/can_toolbox/blf_mat/`, commit `0472d564426c2784249c5d995daffc54275d94ab`.
- **Do not edit these files.** Change them in CAN Toolbox, copy them again byte for byte (LF line endings) and update the commit above. `python scripts/check_vendored.py PATH_TO_CAN_TOOLBOX` compares the copy with a checkout.
- The `__init__.py` files belong to this repository. `sil_logs.py` loads the modules under their own `can_toolbox` names, so an installed `can_toolbox` package is neither used nor changed.

## License

```text
MIT License

Copyright (c) 2026 Long Vo Thien

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
