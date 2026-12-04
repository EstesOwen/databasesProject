#!/bin/bash
python -m venv venv # create a virtual environment where we can install packages
source venv/bin/activate # enter the virtual environment
pip install -r requirements.txt # install necessary libraries