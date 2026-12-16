import os
from dotenv import load_dotenv

load_dotenv()

key_a = os.getenv("CLIENT_A_API_KEY")
key_b = os.getenv("CLIENT_B_API_KEY")

print("Client A key loaded:", bool(key_a))
print("Client B key loaded:", bool(key_b))
print("Keys are different:", key_a != key_b)