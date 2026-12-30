#!/bin/bash
set -e

printf '\nDeleting the polar Minikube cluster...\n'
minikube delete --profile polar
printf '\nThe polar Minikube cluster was deleted.\n'
