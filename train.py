"""
Daily step 6 (run_daily.bat): training, then a dated copy of bias_weights.json.

While every LEARN_* flag in pipeline/self_trainer.py is False (fix plan F1),
training changes nothing and only prints the fixed values in use. The copy
goes to reports/weights_history/ because bias_weights.json is no longer
tracked in git (fix plan F3).
"""

from pipeline.self_trainer import run_training, snapshot_weights

run_training()
copy = snapshot_weights()
print(f"Weights copy saved: {copy}" if copy else "No bias_weights.json to copy.")
